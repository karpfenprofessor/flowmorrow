"""LamaH input discovery, coverage and atomic hourly prepared snapshots."""

from datetime import datetime, time, timezone
import json
from uuid import uuid4

from flowmorrow.preparation import common_range, step_count
from flowmorrow.storage.chart_viewer import selected_gauges


# Source units from LamaH-CE, Appendix A2. No unit conversions or fills.
VARIABLES = {
    "qobs": ("Discharge", "m³/s", "water"),
    "prec": ("Precipitation", "mm", "weather"),
    "2m_temp": ("2 m air temperature", "°C", "weather"),
    "swe": ("Snow water equivalent", "mm", "weather"),
}
SCHEMA = """
    ALTER TABLE prepared_datasets ADD COLUMN IF NOT EXISTS target_station_id VARCHAR;
    ALTER TABLE prepared_datasets ADD COLUMN IF NOT EXISTS source_type VARCHAR DEFAULT 'legacy';
    ALTER TABLE prepared_measurements ADD COLUMN IF NOT EXISTS source_gauge_id INTEGER;
    ALTER TABLE prepared_measurements ADD COLUMN IF NOT EXISTS role VARCHAR;
    ALTER TABLE prepared_measurements ADD COLUMN IF NOT EXISTS source_files VARCHAR;
    ALTER TABLE prepared_observations ADD COLUMN IF NOT EXISTS import_run_id VARCHAR;
"""


def series_id(gauge_id, variable):
    return f"lamah:{gauge_id}:{variable}"


def inputs(database, river, target):
    with database.lock:
        return _inputs(database, river, target)


def _inputs(database, river, target):
    """Follow only known direct links; never bypass unknown network neighbours."""
    gauges = selected_gauges(database, river)
    by_station = {row["id"]: row for row in gauges}
    if target not in by_station:
        raise ValueError("Choose a checked target gauge with imported LamaH discharge.")
    if not database.query(
        "SELECT 1 FROM lamah_discharge_hourly WHERE gauge_id=? AND isfinite(qobs) LIMIT 1",
        [by_station[target]["gauge_id"]],
    ):
        raise ValueError("The target has no valid imported discharge.")
    topology = {row["id"]: row for row in database.query("""
        SELECT id, lamah_upstream_station_ids
        FROM stations WHERE kind='water'
    """)}
    notes = ["Only checked gauges connected by known LamaH links are offered. "
             "Unknown neighbours are not bypassed; basin coverage may be incomplete."]
    upstream = {}
    seen = {target}

    def visit(sid, depth):
        row = topology.get(sid, {})
        links = row.get("lamah_upstream_station_ids")
        if links is None:
            notes.append(f"Upstream topology unavailable at station {sid}.")
            return
        for parent in json.loads(links):
            if parent in seen:
                raise ValueError("Cycle or duplicate branch in the stored LamaH topology.")
            seen.add(parent)
            if parent in by_station:
                upstream[parent] = depth
            visit(parent, depth + 1)

    visit(target, 1)
    candidates = [(target, 0), *sorted(upstream.items(), key=lambda item: (item[1], item[0]))]
    gauge_ids = [by_station[sid]["gauge_id"] for sid, _ in candidates]
    coverage = {}
    # Scan each source table once, not once per variable or basin. Other imported
    # weather columns must not influence coverage for the three chosen variables.
    for table, variables in (
        ("lamah_discharge_hourly", ("qobs",)),
        ("lamah_b_weather_hourly", ("prec", "2m_temp", "swe")),
    ):
        aggregates = []
        for variable in variables:
            aggregates.extend([
                f'CAST(min(observed_at) FILTER (WHERE isfinite("{variable}")) AS VARCHAR)',
                f'CAST(max(observed_at) FILTER (WHERE isfinite("{variable}")) AS VARCHAR)',
                f'count(*) FILTER (WHERE isfinite("{variable}"))',
            ])
        result = database.connection.execute(f"""
            SELECT gauge_id, {", ".join(aggregates)}
            FROM {table} WHERE gauge_id IN (SELECT unnest(?::INTEGER[])) GROUP BY gauge_id
        """, [gauge_ids]).fetchall()
        for gauge, *values in result:
            for index, variable in enumerate(variables):
                first, last, valid = values[index * 3:index * 3 + 3]
                coverage[gauge, variable] = {
                    "first_day": first, "last_day": last, "valid_count": valid}
    rows = []
    for sid, depth in candidates:
        gauge = by_station[sid]
        for variable, (_, unit, kind) in VARIABLES.items():
            info = coverage.get((gauge["gauge_id"], variable),
                                {"first_day": None, "last_day": None, "valid_count": 0})
            rows.append({
                "id": series_id(gauge["gauge_id"], variable), "station_id": sid,
                "name": gauge["name"], "gauge_id": gauge["gauge_id"],
                "parameter": variable, "unit": unit, "kind": kind,
                "role": "target" if sid == target and variable == "qobs" else "predictor",
                "depth": depth, "time_basis": "UTC", **info,
                "default": bool(info["valid_count"] and
                                (sid == target or (variable == "qobs" and depth == 1))),
            })
    return rows, notes


def _selection(database, river, target, ids, start=None, end=None):
    rows, _ = inputs(database, river, target)
    ids = sorted(set(ids or []))
    target_id = next(row["id"] for row in rows if row["role"] == "target")
    if target_id not in ids:
        raise ValueError("Target discharge must remain selected.")
    first, last = common_range(rows, ids)
    by_id = {row["id"]: row for row in rows}
    chosen = [by_id[sid] for sid in ids]

    def boundary(value, final):
        if not value:
            return last if final else first
        try:
            result = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            raise ValueError("Choose valid UTC dates or hourly timestamps.") from None
        if len(value) == 10:
            result = datetime.combine(result.date(), time(23) if final else time())
        if result.tzinfo is not None or result.minute or result.second or result.microsecond:
            raise ValueError("Trim boundaries must be whole UTC hours without an offset.")
        return result

    trim_start, trim_end = boundary(start, False), boundary(end, True)
    # Calendar-date controls include endpoint days, clipped to valid shared hours.
    trim_start, trim_end = max(first, trim_start), min(last, trim_end)
    if trim_start > trim_end:
        raise ValueError("The chosen trim has no hours inside the shared input range.")
    return chosen, trim_start, trim_end


def _source_sql(rows):
    """Identifiers come only from the fixed variable registry; values are bound."""
    parts, params = [], []
    for row in rows:
        variable = row["parameter"]
        discharge = variable == "qobs"
        table = "lamah_discharge_hourly" if discharge else "lamah_b_weather_hourly"
        quality = "ckhs, qceq, qcol" if discharge else "NULL AS ckhs, NULL AS qceq, NULL AS qcol"
        parts.append(f"""
            SELECT ? AS series_id, observed_at,
                   CASE WHEN isfinite("{variable}") THEN "{variable}" END AS value,
                   {quality}, import_run_id
            FROM {table} WHERE gauge_id=?
              AND observed_at BETWEEN ?::TIMESTAMP AND ?::TIMESTAMP
        """)
        params.extend([row["id"], row["gauge_id"]])
    return parts, params


def _aligned_sql(rows, start, end):
    parts, raw_params = _source_sql(rows)
    source_params = []
    for i in range(len(rows)):
        source_params.extend([*raw_params[i * 2:i * 2 + 2], start, end])
    sql = f"""
        WITH source AS ({" UNION ALL ".join(parts)})
        SELECT ids.series_id, hours.observed_at, s.value, s.ckhs, s.qceq, s.qcol, s.import_run_id
        FROM (SELECT unnest(?::VARCHAR[]) AS series_id) ids
        CROSS JOIN generate_series(?::TIMESTAMP, ?::TIMESTAMP, INTERVAL '1 hour') hours(observed_at)
        LEFT JOIN source s USING (series_id, observed_at)
    """
    return sql, [*source_params, [row["id"] for row in rows], start, end]


def preview(database, ids, river, target, start=None, end=None):
    """Consistent source read, without changing either inputs or saved snapshots."""
    with database.transaction() as con:
        rows, first, last = _selection(database, river, target, ids, start, end)
        sql, params = _aligned_sql(rows, first, last)
        con.execute("CREATE OR REPLACE TEMP TABLE lamah_preparation_preview AS " + sql, params)
        sql, params = "SELECT * FROM lamah_preparation_preview", []
        stats = con.execute(f"""
            WITH aligned AS ({sql}), numbered AS (
                SELECT *, count(value) OVER (PARTITION BY series_id ORDER BY observed_at) AS gap
                FROM aligned
            ), gaps AS (
                SELECT series_id, gap, count(*) AS length FROM numbered
                WHERE value IS NULL GROUP BY series_id, gap
            )
            SELECT series_id, count(value), count(*) - count(value),
                   coalesce((SELECT max(length) FROM gaps g WHERE g.series_id=a.series_id), 0)
            FROM aligned a GROUP BY series_id
        """, params).fetchall()
        complete = con.execute(f"""
            WITH aligned AS ({sql})
            SELECT count(*) FROM (
                SELECT observed_at FROM aligned GROUP BY observed_at
                HAVING count(value)=?
            )
        """, [*params, len(rows)]).fetchone()[0]
        con.execute("DROP TABLE lamah_preparation_preview")
    counts = {sid: (valid, missing, longest) for sid, valid, missing, longest in stats}
    return {
        "first_day": str(first), "last_day": str(last), "step_count": step_count(first, last),
        "complete_hours": complete,
        "measurements": [{**row, "valid_count": counts[row["id"]][0],
                          "missing_count": counts[row["id"]][1],
                          "longest_gap": counts[row["id"]][2]} for row in rows],
    }


def prepare(database, ids, river, target, start=None, end=None, run_id=None, report=None):
    """Validate, align and publish from one source transaction; never fill gaps."""
    run_id = run_id or uuid4().hex
    report = report or (lambda *args: None)
    report("validate", "running", "Checking target, topology, selection and UTC coverage…")
    with database.transaction() as con:
        rows, first, last = _selection(database, river, target, ids, start, end)
        report("validate", "completed", f"{len(rows)} selected series.")
        report("trim", "running", "Aligning a continuous UTC hourly grid; gaps stay missing…")
        sql, params = _aligned_sql(rows, first, last)
        con.execute("CREATE OR REPLACE TEMP TABLE lamah_preparation_stage AS " + sql, params)
        counts = {sid: (valid, missing) for sid, valid, missing in con.execute("""
            SELECT series_id, count(value), count(*) - count(value)
            FROM lamah_preparation_stage GROUP BY series_id
        """).fetchall()}
        hours = step_count(first, last)
        report("trim", "completed", f"{hours:,} hours · no interpolation, aggregation or zero filling.")
        report("save", "running", "Replacing only this river's saved snapshot…")
        for table in ("prepared_observations", "prepared_measurements", "prepared_datasets"):
            con.execute(f"DELETE FROM {table} WHERE river_id=?", [river])
        con.execute("""
            INSERT INTO prepared_datasets
                (river_id, run_id, created_at, first_at, last_at, measurement_count,
                 step_count, row_count, missing_count, time_basis, target_station_id, source_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'UTC', ?, 'lamah_b')
        """, [river, run_id, datetime.now(timezone.utc).isoformat(), first, last, len(rows),
              hours, hours * len(rows), sum(gaps for _, gaps in counts.values()), target])
        for row in rows:
            # Include files for every import represented in this series, not just
            # the most recent inventory. Copy provenance so snapshots stand alone.
            files = database.query("""
                SELECT f.run_id, f.source_path, f.sha256
                FROM lamah_import_files f
                WHERE f.gauge_id=? AND f.kind=?
                  AND f.run_id IN (SELECT DISTINCT import_run_id
                       FROM lamah_preparation_stage WHERE series_id=?)
                ORDER BY f.run_id, f.source_path
            """, [row["gauge_id"], "discharge" if row["kind"] == "water" else "weather", row["id"]])
            valid, missing = counts[row["id"]]
            con.execute("""
                INSERT INTO prepared_measurements
                    (river_id, series_id, station_id, station_name, parameter, unit, kind,
                     valid_count, missing_count, source_gauge_id, role, source_files)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [river, row["id"], row["station_id"], row["name"], row["parameter"],
                  row["unit"], row["kind"], valid, missing,
                  row["gauge_id"], row["role"], json.dumps(files)])
        con.execute("""
            INSERT INTO prepared_observations
                (river_id, series_id, observed_at, value, ckhs, qceq, qcol, import_run_id)
            SELECT ?, series_id, observed_at, value, ckhs, qceq, qcol, import_run_id
            FROM lamah_preparation_stage
        """, [river])
        con.execute("DROP TABLE lamah_preparation_stage")
        summary = database.prepared_summary(river)
    report("save", "completed", "Snapshot saved. Source measurements are unchanged.")
    return summary

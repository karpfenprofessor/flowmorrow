"""Validated local LamaH-CE inputs, staged separately before atomic publication."""

import csv
import hashlib
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from uuid import uuid4

import duckdb

from flowmorrow.rivers import get_river
from flowmorrow.storage.catchment_files import checked_path


# Keep original column names and units. These are B basin averages, not weather
# station observations. Calendar helper fields are not used to derive timestamps.
WEATHER_COLUMNS = (
    "2m_temp", "2m_dp_temp", "10m_wind_u", "10m_wind_v", "fcst_alb",
    "lai_high_veg", "lai_low_veg", "swe", "surf_net_solar_rad",
    "surf_net_therm_rad", "surf_press", "total_et", "prec", "volsw_123", "volsw_4",
)
CALENDAR = ("YYYY", "MM", "DD", "hh", "mm")
SQL_CALENDAR = ("source_year", "source_month", "source_day", "source_hour", "source_minute")
DISCHARGE_COLUMNS = ("qobs", "ckhs", "qceq", "qcol")
WEATHER_SQL = ", ".join(f'"{name}" DOUBLE' for name in WEATHER_COLUMNS)
SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS lamah_import_runs (
        id VARCHAR PRIMARY KEY, river_id VARCHAR, started_at VARCHAR,
        finished_at VARCHAR, status VARCHAR, log VARCHAR,
        dataset VARCHAR DEFAULT 'LamaH-CE', time_basis VARCHAR DEFAULT 'UTC',
        interval_definition VARCHAR DEFAULT '[timestamp, timestamp + 1 hour)'
    );
    CREATE TABLE IF NOT EXISTS lamah_gauges (
        gauge_id INTEGER PRIMARY KEY, station_id VARCHAR UNIQUE NOT NULL
    );
    CREATE TABLE IF NOT EXISTS lamah_discharge_hourly (
        gauge_id INTEGER, observed_at TIMESTAMP, qobs DOUBLE,
        ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR, import_run_id VARCHAR,
        PRIMARY KEY (gauge_id, observed_at)
    );
    CREATE TABLE IF NOT EXISTS lamah_b_weather_hourly (
        gauge_id INTEGER, observed_at TIMESTAMP, {WEATHER_SQL}, import_run_id VARCHAR,
        PRIMARY KEY (gauge_id, observed_at)
    );
    CREATE TABLE IF NOT EXISTS lamah_import_files (
        run_id VARCHAR, gauge_id INTEGER, kind VARCHAR, source_path VARCHAR,
        sha256 VARCHAR, row_count BIGINT, missing_count BIGINT,
        first_at TIMESTAMP, last_at TIMESTAMP, valid_first_at TIMESTAMP,
        valid_last_at TIMESTAMP, valid_count BIGINT,
        PRIMARY KEY (run_id, gauge_id, kind)
    );
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _stage_file(con, path, gauge, kind, run_id):
    """Strict CSV conversion in an isolated DuckDB; no app lock while parsing."""
    weather = kind == "weather"
    values = WEATHER_COLUMNS if weather else DISCHARGE_COLUMNS
    expected = (*CALENDAR, "DOY", "HOD", *values) if weather else (*CALENDAR, *values)
    with path.open(encoding="utf-8-sig", newline="") as file:
        header = next(csv.reader(file, delimiter=";"), [])
    if tuple(header) != expected:
        raise ValueError(f"{path.name}: unexpected {kind} CSV columns")
    checksum = _digest(path)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE raw AS
        SELECT * FROM read_csv(?, delim=';', header=true, all_varchar=true, names=?,
                              strict_mode=true, null_padding=false)
    """, [str(path), [*SQL_CALENDAR, *expected[len(CALENDAR):]]])
    if not con.execute("SELECT count(*) FROM raw").fetchone()[0]:
        raise ValueError(f"{path.name}: empty time series")
    # CAST deliberately fails on malformed values rather than silently losing data.
    con.execute("""
        CREATE OR REPLACE TEMP TABLE timed AS
        SELECT *, make_timestamp(CAST(source_year AS INTEGER), CAST(source_month AS INTEGER),
            CAST(source_day AS INTEGER), CAST(source_hour AS INTEGER),
            CAST(source_minute AS INTEGER), 0) AS stamp
        FROM raw
    """)
    invalid = ('stamp IS NULL OR CAST(source_minute AS INTEGER) <> 0 '
               'OR CAST(source_hour AS INTEGER) NOT BETWEEN 0 AND 23')
    invalid += " OR " + " OR ".join(
        f'NOT coalesce(regexp_full_match("{column}", \'[0-9]+\'), false)'
        for column in SQL_CALENDAR)
    if weather:
        # Source DOY can differ from the calendar date near 23:00 in summer.
        # The documented UTC YYYY/MM/DD/hh/mm fields are authoritative; never
        # reinterpret them through local daylight saving time or helper DOY.
        invalid += (' OR CAST(DOY AS INTEGER) NOT BETWEEN 1 AND 366 OR DOY IS NULL'
                    ' OR CAST(HOD AS INTEGER) IS DISTINCT FROM hour(stamp)')
    if con.execute(f"SELECT count(*) FROM timed WHERE {invalid}").fetchone()[0]:
        raise ValueError(f"{path.name}: invalid hourly calendar")
    if con.execute("SELECT count(*) - count(DISTINCT stamp) FROM timed").fetchone()[0]:
        raise ValueError(f"{path.name}: duplicate hourly timestamps")
    numeric = WEATHER_COLUMNS if weather else ("qobs",)
    for column in numeric:
        if con.execute(
            f'SELECT count(*) FROM timed WHERE "{column}" IS NULL '
            f'OR NOT isfinite(CAST("{column}" AS DOUBLE))'
        ).fetchone()[0]:
            raise ValueError(f"{path.name}: missing or non-finite {column}; expected -999")
    if not weather:
        if con.execute("""
            SELECT count(*) FROM timed WHERE CAST(qobs AS DOUBLE) < 0
                AND CAST(qobs AS DOUBLE) <> -999
                OR ckhs IS NULL OR qceq IS NULL OR qcol IS NULL
        """).fetchone()[0]:
            raise ValueError(f"{path.name}: invalid discharge or missing quality fields")
    expressions = [
        f'nullif(CAST("{column}" AS DOUBLE), -999) AS "{column}"'
        if column in numeric else f'"{column}"'
        for column in values
    ]
    table = "lamah_b_weather_hourly" if weather else "lamah_discharge_hourly"
    con.execute(f"INSERT INTO {table} SELECT ?, stamp, {', '.join(expressions)}, ? "
                "FROM timed ORDER BY stamp", [gauge, run_id])
    missing = " OR ".join(f'"{column}" IS NULL' for column in numeric)
    stats = con.execute(f"""
        SELECT count(*), count(*) FILTER (WHERE {missing}), min(observed_at), max(observed_at),
            min(observed_at) FILTER (WHERE NOT ({missing})),
            max(observed_at) FILTER (WHERE NOT ({missing})),
            count(*) FILTER (WHERE NOT ({missing}))
        FROM {table} WHERE gauge_id=?
    """, [gauge]).fetchone()
    if _digest(path) != checksum:
        raise ValueError(f"{path.name}: source changed while importing")
    return checksum, stats


def import_lamah_b(database, river="gail", report=None, run_id=None):
    """Import all exactly matched river water gauges, including unchecked ones.

    Unmatched gauges are logged and skipped. A missing/malformed file for any
    matched gauge fails the entire import; previous published data stays intact.
    """
    get_river(river)
    report = report or (lambda message: None)
    run_id = run_id or uuid4().hex
    messages = []

    def log(message):
        messages.append(message)
        report(message)

    database.execute(
        "INSERT INTO lamah_import_runs (id, river_id, started_at, status, log) "
        "VALUES (?, ?, ?, 'running', '')", [run_id, river, _now()])
    try:
        log(f"Reading local LamaH B inputs for {river}; all river water stations, including unchecked.")
        source = checked_path(database.directory, "lamah-ce")
        attributes = checked_path(source, "gauges", "attributes", "Gauge_attributes.csv")
        by_govnr = {}
        with attributes.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file, delimiter=";"):
                if row["country"] == "AUT":
                    by_govnr.setdefault(row["govnr"], set()).add(int(row["ID"]))
        stations = database.query("""
            SELECT s.id, s.name FROM stations s
            JOIN river_stations rs ON rs.station_id=s.id
            WHERE rs.river_id=? AND s.kind='water' ORDER BY s.id
        """, [river])
        matched = {}
        for station in stations:
            ids = by_govnr.get(station["id"], set())
            if len(ids) != 1:
                log(f"{station['name']} · eHYD {station['id']}: "
                    + ("ambiguous LamaH ID; skipped." if ids else "no exact LamaH ID; skipped."))
                continue
            gauge = next(iter(ids))
            if gauge <= 0 or gauge in matched:
                raise ValueError(f"Ambiguous or invalid LamaH gauge ID: {gauge}")
            matched[gauge] = station
        if not matched:
            raise ValueError("No river water stations have an exact LamaH gauge match.")
        # A separate on-disk database bounds memory and avoids holding the app
        # connection during CSV scans. Only validated typed tables are published.
        with TemporaryDirectory(prefix="lamah-stage-", dir=database.directory) as directory:
            stage_path = checked_path(directory, "stage.duckdb")
            with duckdb.connect(str(stage_path)) as stage:
                stage.execute(SCHEMA)
                for gauge, station in matched.items():
                    stage.execute("INSERT INTO lamah_gauges VALUES (?, ?)", [gauge, station["id"]])
                    for kind, parts in (
                        ("discharge", ("gauges", "discharge", "hourly")),
                        ("weather", ("incremental", "weather", "hourly")),
                    ):
                        path = checked_path(source, *parts, f"ID_{gauge}.csv")
                        checksum, stats = _stage_file(stage, path, gauge, kind, run_id)
                        stage.execute("INSERT INTO lamah_import_files VALUES "
                                      "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                      [run_id, gauge, kind, path.relative_to(source).as_posix(),
                                       checksum, *stats])
                        count, missing, first, last, *_ = stats
                        log(f"{station['name']} · eHYD {station['id']} · LamaH {gauge} · "
                            f"{kind}: {count:,} rows, {missing:,} rows with missing values; "
                            f"{first} → {last} UTC.")
            log("Validation complete. Publishing discharge and B basin weather atomically…")
            with database.lock:
                # ATTACH does not accept a bound parameter; quote the generated path.
                literal = str(stage_path).replace("'", "''")
                database.connection.execute(f"ATTACH '{literal}' AS lamah_stage (READ_ONLY)")
                try:
                    with database.transaction() as con:
                        conflicts = con.execute("""
                            SELECT count(*) FROM lamah_stage.lamah_gauges n JOIN lamah_gauges old
                            ON (n.gauge_id=old.gauge_id AND n.station_id<>old.station_id)
                            OR (n.station_id=old.station_id AND n.gauge_id<>old.gauge_id)
                        """).fetchone()[0]
                        if conflicts:
                            raise ValueError("LamaH mapping conflicts with previously imported gauges.")
                        con.execute("INSERT INTO lamah_gauges SELECT * FROM lamah_stage.lamah_gauges "
                                    "ON CONFLICT DO NOTHING")
                        for table in ("lamah_discharge_hourly", "lamah_b_weather_hourly"):
                            con.execute(f"DELETE FROM {table} WHERE gauge_id IN "
                                        "(SELECT gauge_id FROM lamah_stage.lamah_gauges)")
                            con.execute(f"INSERT INTO {table} SELECT * FROM lamah_stage.{table}")
                        con.execute("INSERT INTO lamah_import_files SELECT * FROM "
                                    "lamah_stage.lamah_import_files")
                        log(f"Imported {len(matched)} gauges. Prepared snapshots and selections unchanged.")
                        con.execute("UPDATE lamah_import_runs SET status='success', finished_at=?, log=? "
                                    "WHERE id=?", [_now(), "\n".join(messages), run_id])
                finally:
                    database.connection.execute("DETACH lamah_stage")
        return run_id
    except Exception as exc:
        log(f"Import failed; previously published data retained: {exc}")
        database.execute("UPDATE lamah_import_runs SET status='failed', finished_at=?, log=? WHERE id=?",
                         [_now(), "\n".join(messages), run_id])
        raise


def latest_imports(database):
    """Small cached status records for the worker/UI, including after a restart."""
    return {row["river_id"]: row for row in database.query("""
        SELECT * FROM lamah_import_runs
        QUALIFY row_number() OVER (PARTITION BY river_id ORDER BY started_at DESC, id DESC)=1
    """)}

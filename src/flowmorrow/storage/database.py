"""Serialized, short DuckDB transactions for discovery and model workflows."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4

import duckdb
import pandas as pd

from flowmorrow.rivers import get_river
from flowmorrow.preparation import common_range, step_count
from flowmorrow.storage.legacy_cleanup import retire_measurements
from flowmorrow.storage.model_cleanup import retire_models
from flowmorrow.storage.hourly_migration import PREPARED_SCHEMA, migrate_hourly_preparation
from flowmorrow.storage.lamah_measurements import SCHEMA as LAMAH_SCHEMA


def now():
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, directory=None):
        self.directory = Path(directory or os.environ.get("FLOWMORROW_DATA_DIR", "data"))
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.connection = duckdb.connect(str(self.directory / "flowmorrow.duckdb"))
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS stations (
                id VARCHAR PRIMARY KEY, name VARCHAR, watercourse VARCHAR,
                lon DOUBLE, lat DOUBLE, metadata VARCHAR
            );
            CREATE TABLE IF NOT EXISTS hourly_series (
                id VARCHAR PRIMARY KEY, station_id VARCHAR, parameter VARCHAR,
                unit VARCHAR,
                last_success VARCHAR
            );
            CREATE TABLE IF NOT EXISTS hourly_observations (
                series_id VARCHAR, observed_at TIMESTAMP, value DOUBLE,
                original_value VARCHAR, ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR,
                PRIMARY KEY (series_id, observed_at)
            );
            CREATE TABLE IF NOT EXISTS discovery_runs (
                id VARCHAR PRIMARY KEY, started_at VARCHAR, finished_at VARCHAR,
                status VARCHAR, message VARCHAR
            );
            CREATE TABLE IF NOT EXISTS discovery_events (
                id VARCHAR PRIMARY KEY, run_id VARCHAR, created_at VARCHAR,
                message VARCHAR
            );
        """)
        # Compatibility upgrades precede the one-time retirement cleanup.
        self.connection.execute("ALTER TABLE hourly_series DROP COLUMN IF EXISTS archive_path")
        self.connection.execute("""
            ALTER TABLE hourly_series ADD COLUMN IF NOT EXISTS time_basis VARCHAR
                DEFAULT 'unspecified wall-clock';
            ALTER TABLE hourly_observations ADD COLUMN IF NOT EXISTS quality_flag VARCHAR;
        """)
        # Additive migration for databases created before user-controlled syncing.
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS catalog_available BOOLEAN DEFAULT true")
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS kind VARCHAR DEFAULT 'water'")
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS provider VARCHAR DEFAULT 'ehyd'")
        self.connection.execute("""
            ALTER TABLE stations ADD COLUMN IF NOT EXISTS lamah_id INTEGER;
            ALTER TABLE stations ADD COLUMN IF NOT EXISTS lamah_order INTEGER;
            ALTER TABLE stations ADD COLUMN IF NOT EXISTS lamah_upstream_station_ids VARCHAR;
            ALTER TABLE stations ADD COLUMN IF NOT EXISTS lamah_downstream_station_id VARCHAR;
        """)
        self.connection.execute(PREPARED_SCHEMA)
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS weather_forecast_runs (
                river_id VARCHAR PRIMARY KEY, model_run TIMESTAMPTZ, synced_at TIMESTAMPTZ
            );
            CREATE TABLE IF NOT EXISTS weather_forecast_hours (
                river_id VARCHAR, station_id VARCHAR, valid_at TIMESTAMPTZ,
                precipitation DOUBLE, temperature DOUBLE,
                PRIMARY KEY (river_id, station_id, valid_at)
            );
        """)
        self.connection.execute("ALTER TABLE discovery_runs ADD COLUMN IF NOT EXISTS catalog_version INTEGER DEFAULT 1")
        self._migrate_rivers()
        self.connection.execute("""
            UPDATE discovery_runs SET status='interrupted', finished_at=?,
                message='Application stopped before discovery completed'
            WHERE status='running'
        """, [now()])
        retire_measurements(self)
        migrate_hourly_preparation(self)
        retire_models(self)
        self._prune_retired_schema()
        self.connection.execute(LAMAH_SCHEMA)
        self.connection.execute("""
            UPDATE lamah_import_runs SET status='interrupted', finished_at=?,
                log=coalesce(log, '') || '\nApplication stopped before import completed; retry the import.'
            WHERE status='running'
        """, [now()])

    def _prune_retired_schema(self):
        """Remove unused catalogue fields without changing existing visibility."""
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info('stations')").fetchall()}
        if "closed" in columns:
            # DuckDB cannot commit an UPDATE and DROP COLUMN on the same table
            # together. Preserve eligibility first; a failed DDL step is safe
            # to retry because the old flag remains and this update is idempotent.
            with self.transaction() as con:
                con.execute("UPDATE stations SET catalog_available=false WHERE closed IS NOT FALSE")
        with self.transaction() as con:
            for column in ("closed", "status", "discovered_at"):
                con.execute(f"ALTER TABLE stations DROP COLUMN IF EXISTS {column}")
            for column in ("source_path", "metadata"):
                con.execute(f"ALTER TABLE hourly_series DROP COLUMN IF EXISTS {column}")
            con.execute("DROP TABLE IF EXISTS rivers")

    @contextmanager
    def transaction(self):
        with self.lock:
            self.connection.execute("BEGIN")
            try:
                yield self.connection
                self.connection.execute("COMMIT")
            except BaseException:
                self.connection.execute("ROLLBACK")
                raise

    def _migrate_rivers(self):
        """Upgrade legacy station memberships; Daily selections are retired."""
        with self.transaction() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS river_stations (
                    river_id VARCHAR, station_id VARCHAR,
                    discovered BOOLEAN DEFAULT true, manual BOOLEAN DEFAULT false,
                    PRIMARY KEY (river_id, station_id)
                );
                CREATE TABLE IF NOT EXISTS hourly_station_selections (
                    river_id VARCHAR, station_id VARCHAR,
                    PRIMARY KEY (river_id, station_id)
                );
            """)
            columns = {row[1] for row in con.execute("PRAGMA table_info('stations')").fetchall()}
            if "basin_id" in columns or "sync_enabled" in columns:
                con.execute("""
                    INSERT INTO river_stations (river_id, station_id)
                    SELECT 'gail', id FROM stations
                    ON CONFLICT DO NOTHING
                """)
                for column in ("basin_id", "sync_enabled"):
                    if column in columns:
                        con.execute(f"ALTER TABLE stations DROP COLUMN {column}")
            con.execute("ALTER TABLE discovery_runs ADD COLUMN IF NOT EXISTS river_id VARCHAR DEFAULT 'gail'")

    def close(self):
        with self.lock:
            self.connection.close()

    def query(self, sql, params=None):
        with self.lock:
            cursor = self.connection.execute(sql, params or [])
            columns = [d[0] for d in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def execute(self, sql, params=None):
        with self.lock:
            self.connection.execute(sql, params or [])

    def save_stations(self, stations, river="gail", kinds=None, unavailable_ids=()):
        get_river(river)
        with self.transaction() as con:
            ids = [s["id"] for s in stations]
            if not ids and not kinds and not unavailable_ids:
                raise ValueError("An empty discovery must not withdraw stored stations")
            for sid in unavailable_ids:
                con.execute("UPDATE stations SET catalog_available=false WHERE id=?", [sid])
            for s in stations:
                if not s.get("catalog_available", True):
                    con.execute("UPDATE stations SET catalog_available=false WHERE id=?", [s["id"]])
            stations = [s for s in stations
                        if s.get("catalog_available", True)]
            # Reconcile membership, never global catalogue availability.
            scope = ""
            params = [river]
            if kinds:
                scope = " AND station_id IN (SELECT id FROM stations WHERE kind IN (" + ",".join("?" for _ in kinds) + "))"
                params.extend(kinds)
            con.execute("UPDATE river_stations SET discovered=false WHERE river_id=?" + scope, params)
            for s in stations:
                con.execute("""
                    INSERT INTO stations (id, name, watercourse, lon, lat,
                        metadata, kind, provider)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name, watercourse=excluded.watercourse,
                        lon=excluded.lon, lat=excluded.lat,
                        metadata=excluded.metadata,
                        catalog_available=true,
                        kind=excluded.kind, provider=excluded.provider
                """, [s["id"], s["name"], s["watercourse"], s["lon"], s["lat"],
                      json.dumps(s["metadata"]),
                      s.get("kind", "water"), s.get("provider", "ehyd")])
                con.execute("""
                    INSERT INTO river_stations (river_id, station_id) VALUES (?, ?)
                    ON CONFLICT (river_id, station_id) DO UPDATE SET discovered=true
                """, [river, s["id"]])
            con.execute("DELETE FROM river_stations WHERE river_id=? AND NOT discovered AND NOT manual" + scope,
                        params)
            con.execute("""
                DELETE FROM hourly_station_selections
                WHERE river_id=? AND station_id NOT IN
                    (SELECT station_id FROM river_stations WHERE river_id=?)
            """, [river, river])

    def preparation_measurements(self, river="gail"):
        get_river(river)
        rows = self.query("""
            SELECT s.id, s.station_id, s.parameter, s.unit,
                t.name, t.kind, coalesce(s.time_basis, 'unspecified wall-clock') AS time_basis,
                CAST(min(o.observed_at) FILTER (WHERE isfinite(o.value)) AS VARCHAR) AS first_day,
                CAST(max(o.observed_at) FILTER (WHERE isfinite(o.value)) AS VARCHAR) AS last_day,
                count(o.observed_at) FILTER (WHERE isfinite(o.value)) AS valid_count
            FROM hourly_series s JOIN stations t ON t.id=s.station_id
            JOIN hourly_station_selections hs ON hs.station_id=s.station_id
            JOIN river_stations rs ON rs.river_id=hs.river_id AND rs.station_id=hs.station_id
            LEFT JOIN hourly_observations o ON o.series_id=s.id
            WHERE hs.river_id=? AND t.catalog_available
            GROUP BY s.id, s.station_id, s.parameter, s.unit, t.name, t.kind, s.time_basis
            ORDER BY t.name, s.station_id, s.parameter, s.id
        """, [river])
        for row in rows:
            expected = (step_count(datetime.fromisoformat(row["first_day"]),
                                   datetime.fromisoformat(row["last_day"]))
                        if row["first_day"] else None)
            row["missing_count"] = expected - row["valid_count"] if expected else None
            row["missing_percentage"] = 100 * row["missing_count"] / expected if expected else None
        return rows

    def prepared_chart_series(self, series_ids, start, end, river="gail"):
        """Read the snapshot over inclusive calendar dates, including all hours of the last day."""
        get_river(river)
        if not series_ids or not start or not end:
            return []
        placeholders = ",".join("?" for _ in series_ids)
        return self.query(f"""
            SELECT m.series_id, m.station_id, m.station_name, m.parameter, m.unit,
                o.observed_at AS day, o.value
            FROM prepared_measurements m
            JOIN prepared_observations o
                ON o.river_id=m.river_id AND o.series_id=m.series_id
            WHERE m.river_id=? AND m.series_id IN ({placeholders})
                AND o.observed_at >= ?::TIMESTAMP AND o.observed_at < ?::TIMESTAMP + INTERVAL '1 day'
            ORDER BY m.series_id, o.observed_at
        """, [river, *series_ids, start[:10], end[:10]])

    def prepared_summary(self, river="gail"):
        get_river(river)
        with self.lock:
            rows = self.query("""
                SELECT river_id, run_id, created_at,
                    CAST(first_at AS VARCHAR) AS first_day,
                    CAST(last_at AS VARCHAR) AS last_day,
                    measurement_count, step_count, row_count, missing_count, time_basis
                FROM prepared_datasets WHERE river_id=?
            """, [river])
            if not rows:
                return None
            summary = rows[0]
            summary["measurements"] = self.query("""
                SELECT series_id, station_id, station_name, kind, parameter, unit,
                    valid_count, missing_count
                FROM prepared_measurements WHERE river_id=?
                ORDER BY station_name, parameter, series_id
            """, [river])
            return summary

    def prepare_measurements(self, series_ids, river="gail", run_id=None, report=None):
        """Atomically publish a river's hourly snapshot; never alter source observations."""
        get_river(river)
        ids = sorted(set(series_ids or []))
        run_id = run_id or uuid4().hex
        report = report or (lambda *args: None)
        report("validate", "running", f"Checking {len(ids)} selected hourly measurements…")
        with self.transaction() as con:
            # Validate and read sources under the same lock/transaction as publication.
            measurements = self.preparation_measurements(river)
            start, end = common_range(measurements, ids)
            chosen = [row for row in measurements if row["id"] in ids]
            steps = step_count(start, end)
            basis = chosen[0]["time_basis"]
            report("validate", "completed",
                   f"{len(ids)} inputs · {start} → {end} · {steps:,} hours in common · {basis}.")
            report("trim", "running", "Trimming inputs and making missing hours explicit…")
            placeholders = ",".join("?" for _ in ids)
            con.execute(f"""
                CREATE TEMP TABLE preparation_stage AS
                SELECT s.id AS series_id, d.stamp AS observed_at,
                    CASE WHEN isfinite(o.value) THEN o.value ELSE NULL END AS value,
                    o.quality_flag, TRY_CAST(o.original_value AS DOUBLE) AS source_value,
                    o.original_value, o.ckhs, o.qceq, o.qcol,
                    NULL::VARCHAR AS fill_method, NULL::VARCHAR[] AS donor_station_ids
                FROM hourly_series s
                CROSS JOIN generate_series(?::TIMESTAMP, ?::TIMESTAMP, INTERVAL '1 hour') AS d(stamp)
                LEFT JOIN hourly_observations o ON o.series_id=s.id AND o.observed_at=d.stamp
                WHERE s.id IN ({placeholders})
            """, [start, end, *ids])
            report("trim", "completed", f"{steps * len(ids):,} aligned rows.")
            report("fill", "running", "Filling hourly weather gaps…")
            self._fill_hourly_preparation(con)
            counts = {sid: (valid, missing) for sid, valid, missing in con.execute("""
                SELECT series_id, count(value), count(*) - count(value)
                FROM preparation_stage GROUP BY series_id
            """).fetchall()}
            missing = sum(count[1] for count in counts.values())
            fill_counts = dict(con.execute("""
                SELECT fill_method, count(*) FROM preparation_stage
                WHERE fill_method IS NOT NULL GROUP BY fill_method
            """).fetchall())
            report("fill", "completed",
                   f"{fill_counts.get('station_copy', 0) + fill_counts.get('station_mean', 0):,} "
                   f"donor fills · {fill_counts.get('linear_interpolation', 0):,} temperature "
                   f"interpolations · {fill_counts.get('zero_fallback', 0):,} precipitation zeros · "
                   f"{missing:,} missing values kept as null.")
            report("save", "running", "Saving the new river snapshot in one transaction…")
            for table in ("prepared_observations", "prepared_measurements", "prepared_datasets"):
                con.execute(f"DELETE FROM {table} WHERE river_id=?", [river])
            con.execute("""
                INSERT INTO prepared_datasets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [river, run_id, now(), start, end, len(ids), steps,
                  steps * len(ids), missing, basis])
            for row in chosen:
                valid, gaps = counts[row["id"]]
                con.execute("""
                    INSERT INTO prepared_measurements VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, [river, row["id"], row["station_id"], row["name"], row["parameter"],
                      row["unit"], row["kind"], row["first_day"],
                      row["last_day"], valid, gaps, basis])
            con.execute("""
                INSERT INTO prepared_observations (
                    river_id, series_id, observed_at, value, quality_flag,
                    source_value, original_value, ckhs, qceq, qcol, fill_method, donor_station_ids)
                SELECT ?, * FROM preparation_stage
            """, [river])
            con.execute("DROP TABLE preparation_stage")
            summary = self.prepared_summary(river)
        report("save", "completed", "Saved successfully. Original measurements are unchanged.")
        return summary

    def _fill_hourly_preparation(self, con):
        """Fill staged weather from original donors, then temperature bounds or rain zeros."""
        # Capture bounded temperature runs before donor fills so neither donor-filled
        # endpoints nor a short residual of a longer outage enable interpolation.
        con.execute("""
            CREATE TEMP TABLE preparation_interpolation AS
            WITH bounds AS (
                SELECT p.series_id, p.observed_at, p.value,
                    max(CASE WHEN p.value IS NOT NULL THEN p.observed_at END)
                        OVER preceding AS before_at,
                    min(CASE WHEN p.value IS NOT NULL THEN p.observed_at END)
                        OVER following AS after_at,
                    last_value(p.value IGNORE NULLS) OVER preceding AS before_value,
                    first_value(p.value IGNORE NULLS) OVER following AS after_value
                FROM preparation_stage p
                JOIN hourly_series s ON s.id=p.series_id
                JOIN stations t ON t.id=s.station_id
                WHERE t.kind='weather' AND s.parameter='air_temperature'
                WINDOW preceding AS (PARTITION BY p.series_id ORDER BY p.observed_at
                           ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW),
                       following AS (PARTITION BY p.series_id ORDER BY p.observed_at
                           ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING)
            )
            SELECT series_id, observed_at,
                before_value + (after_value - before_value)
                    * date_diff('hour', before_at, observed_at)
                    / date_diff('hour', before_at, after_at) AS value
            FROM bounds WHERE value IS NULL
                AND date_diff('hour', before_at, after_at) BETWEEN 2 AND 13;

            CREATE TEMP TABLE preparation_donors AS
            WITH readings AS (
                SELECT s.station_id, s.parameter, s.unit, p.observed_at, avg(p.value) AS value
                FROM preparation_stage p
                JOIN hourly_series s ON s.id=p.series_id
                JOIN stations t ON t.id=s.station_id
                WHERE t.kind='weather' AND p.value IS NOT NULL
                GROUP BY s.station_id, s.parameter, s.unit, p.observed_at
            )
            SELECT p.series_id, p.observed_at, avg(d.value) AS value,
                list(d.station_id ORDER BY d.station_id) AS donor_station_ids
            FROM preparation_stage p
            JOIN hourly_series s ON s.id=p.series_id
            JOIN stations t ON t.id=s.station_id
            JOIN readings d ON d.observed_at=p.observed_at
                AND d.parameter=s.parameter AND d.unit=s.unit AND d.station_id<>s.station_id
            WHERE t.kind='weather' AND p.value IS NULL
            GROUP BY p.series_id, p.observed_at;

            UPDATE preparation_stage AS p
            SET value=d.value,
                fill_method=CASE WHEN len(d.donor_station_ids)=1
                    THEN 'station_copy' ELSE 'station_mean' END,
                donor_station_ids=d.donor_station_ids
            FROM preparation_donors d
            WHERE p.series_id=d.series_id AND p.observed_at=d.observed_at;

            UPDATE preparation_stage AS p
            SET value=i.value, fill_method='linear_interpolation'
            FROM preparation_interpolation i
            WHERE p.series_id=i.series_id AND p.observed_at=i.observed_at AND p.value IS NULL;

            UPDATE preparation_stage AS p
            SET value=0, fill_method='zero_fallback'
            FROM hourly_series s JOIN stations t ON t.id=s.station_id
            WHERE p.series_id=s.id AND t.kind='weather'
                AND s.parameter='precipitation' AND p.value IS NULL;

            DROP TABLE preparation_donors;
            DROP TABLE preparation_interpolation;
        """)

    def selected_stations(self, river="gail"):
        get_river(river)
        return self.query("""
            SELECT s.* FROM stations s JOIN river_stations rs ON rs.station_id=s.id
            JOIN hourly_station_selections hs
              ON hs.river_id=rs.river_id AND hs.station_id=s.id
            WHERE rs.river_id=? AND s.catalog_available ORDER BY s.id
        """, [river])

    def replace_weather_forecast(self, river, run, rows):
        frame = pd.DataFrame(rows, columns=["station_id", "valid_at", "precipitation", "temperature"])
        with self.transaction() as con:
            con.execute("DELETE FROM weather_forecast_hours WHERE river_id=?", [river])
            con.execute("INSERT INTO weather_forecast_hours SELECT ?, * FROM frame", [river])
            con.execute("INSERT OR REPLACE INTO weather_forecast_runs VALUES (?, ?, now())",
                        [river, run])

    def weather_forecast(self, river):
        with self.lock:
            runs = self.query("""
                SELECT timezone('UTC', model_run) AS model_run, timezone('UTC', synced_at) AS synced_at
                FROM weather_forecast_runs WHERE river_id=?
            """, [river])
            hours = self.query("""
                SELECT station_id, timezone('UTC', valid_at) AS valid_at, precipitation, temperature
                FROM weather_forecast_hours WHERE river_id=? ORDER BY station_id, valid_at
            """, [river])
        for row in runs:
            for key in ("model_run", "synced_at"):
                row[key] = row[key].replace(tzinfo=timezone.utc)
        for row in hours:
            row["valid_at"] = row["valid_at"].replace(tzinfo=timezone.utc)
        return runs[0] if runs else None, hours

    def catchment_stations(self, river="gail"):
        """Active catalogue rows with the single saved river-scoped selection."""
        get_river(river)
        stations = self.query("""
            SELECT s.*, rs.river_id,
                    ds.name AS lamah_downstream_name,
                    ds.lamah_id AS lamah_downstream_lamah_id,
                    (hs.station_id IS NOT NULL) AS selected
            FROM stations s
            JOIN river_stations rs ON rs.station_id=s.id
            LEFT JOIN stations ds ON ds.id=s.lamah_downstream_station_id
            LEFT JOIN hourly_station_selections hs
              ON hs.river_id=rs.river_id AND hs.station_id=s.id
            WHERE rs.river_id=? AND s.catalog_available
            ORDER BY s.watercourse, s.name
        """, [river])
        coverage = self.query("""
            SELECT h.id, h.station_id, h.parameter, h.unit,
                    h.last_success, h.time_basis,
                   CAST(min(o.observed_at) AS VARCHAR) AS first_day,
                   CAST(max(o.observed_at) AS VARCHAR) AS last_day,
                   date_diff('hour', min(o.observed_at), max(o.observed_at)) + 1
                       AS expected_values,
                   count(o.observed_at) AS valid_values
            FROM hourly_series h
            JOIN river_stations rs ON rs.station_id=h.station_id
            LEFT JOIN hourly_observations o ON o.series_id=h.id AND o.value IS NOT NULL
            WHERE rs.river_id=?
            GROUP BY h.id, h.station_id, h.parameter, h.unit, h.last_success, h.time_basis
            ORDER BY h.parameter, h.id
        """, [river])
        # Use the validated import inventory rather than rescanning millions of
        # wide source rows whenever the discovery UI polls station coverage.
        coverage.extend(self.query("""
            SELECT 'lamah:' || f.kind || ':' || f.gauge_id AS id, g.station_id,
                CASE WHEN f.kind='weather' THEN 'lamah_b_basin_weather'
                     ELSE 'lamah_discharge' END AS parameter,
                CASE WHEN f.kind='weather' THEN '15 variables' ELSE 'm³/s' END AS unit,
                r.finished_at AS last_success, 'UTC' AS time_basis,
                CAST(f.valid_first_at AS VARCHAR) AS first_day,
                CAST(f.valid_last_at AS VARCHAR) AS last_day,
                date_diff('hour', f.valid_first_at, f.valid_last_at) + 1 AS expected_values,
                f.valid_count AS valid_values, g.gauge_id AS source_gauge_id
            FROM lamah_import_files f JOIN lamah_import_runs r ON r.id=f.run_id
            JOIN lamah_gauges g ON g.gauge_id=f.gauge_id
            JOIN river_stations rs ON rs.station_id=g.station_id
            WHERE r.status='success' AND rs.river_id=?
            QUALIFY row_number() OVER (
                PARTITION BY f.gauge_id, f.kind ORDER BY r.finished_at DESC, r.id DESC)=1
        """, [river]))
        for station in stations:
            summaries = [row for row in coverage if row["station_id"] == station["id"]]
            if station.get("lamah_id") is None:
                station["lamah_id"] = next(
                    (row["source_gauge_id"] for row in summaries if "source_gauge_id" in row), None)
            for row in summaries:
                expected = row["expected_values"]
                row["missing_values"] = expected - row["valid_values"] if expected else None
                row["missing_percentage"] = (
                    100 * row["missing_values"] / expected if expected else None)
            station["downloaded_measurements"] = summaries
            station["measurements"] = ", ".join(
                f"{row['parameter']} (hourly)" for row in summaries)
            station["last_success"] = max(
                (row["last_success"] for row in summaries if row["last_success"]), default=None)
        return stations

    def selected_station_ids(self, river="gail"):
        get_river(river)
        return [s["station_id"] for s in self.query("""
            SELECT hs.station_id FROM hourly_station_selections hs
            JOIN river_stations rs
              ON rs.river_id=hs.river_id AND rs.station_id=hs.station_id
            JOIN stations s ON s.id=hs.station_id
            WHERE hs.river_id=? AND s.catalog_available ORDER BY hs.station_id
        """, [river])]

    def apply_selection(self, station_ids, river="gail", kind=None):
        """Save Catchment Area choices without downloading or deleting data."""
        get_river(river)
        selected = set(station_ids)
        with self.lock:
            saved = set(self.selected_station_ids(river))
            selected = self._validated_selection(selected, river, kind, saved)
            deselected = saved - selected
            with self.transaction() as con:
                con.execute("DELETE FROM hourly_station_selections WHERE river_id=?", [river])
                for sid in sorted(selected):
                    con.execute("""
                        INSERT INTO hourly_station_selections (river_id, station_id)
                        VALUES (?, ?)
                    """, [river, sid])
            return len(deselected)

    def _validated_selection(self, selected, river, kind, saved):
        """Validate and merge table choices while the caller holds the lock."""
        stations = self.query("""
            SELECT s.id, s.kind, s.metadata FROM stations s
            JOIN river_stations rs ON rs.station_id=s.id
            WHERE rs.river_id=? AND s.catalog_available
        """, [river])
        known = {s["id"] for s in stations}
        if not selected <= known:
            raise ValueError("Selection contains unknown stations; refresh the table")
        if kind is not None:
            scoped = {s["id"] for s in stations if s["kind"] == kind}
            if not selected <= scoped:
                raise ValueError("Selection contains stations from the other table")
            selected |= saved - scoped
        for station in stations:
            if station["kind"] != "weather":
                continue
            group = json.loads(station["metadata"]).get("group_id")
            if (station["id"] in selected and group is not None
                    and f"geosphere:{group}" in selected):
                raise ValueError("Choose either a combined weather history or its component stations, not both")
        return selected

    def log_discovery(self, run_id, message):
        with self.transaction() as con:
            con.execute("INSERT INTO discovery_events VALUES (?, ?, ?, ?)",
                        [uuid4().hex, run_id, now(), message])
            con.execute("UPDATE discovery_runs SET message=? WHERE id=?", [message, run_id])

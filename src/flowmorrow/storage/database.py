"""Serialized, short DuckDB transactions shared by UI readers and sync worker."""

from contextlib import contextmanager
import csv
from datetime import date, datetime, timezone, timedelta
import json
import hashlib
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4
import warnings

import duckdb
import pandas as pd

from flowmorrow.rivers import RIVERS, get_river
from flowmorrow.preparation import check_frequency, common_range, step_count


def now():
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, directory=None):
        self.directory = Path(directory or os.environ.get("FLOWMORROW_DATA_DIR", "data"))
        self.directory.mkdir(parents=True, exist_ok=True)
        self.archives = self.directory / "csv"
        self.archives.mkdir(exist_ok=True)
        self.lock = RLock()
        self.connection = duckdb.connect(str(self.directory / "flowmorrow.duckdb"))
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS stations (
                id VARCHAR PRIMARY KEY, name VARCHAR, watercourse VARCHAR,
                lon DOUBLE, lat DOUBLE, closed BOOLEAN,
                metadata VARCHAR, discovered_at VARCHAR, status VARCHAR
            );
            CREATE TABLE IF NOT EXISTS series (
                id VARCHAR PRIMARY KEY, station_id VARCHAR, parameter VARCHAR,
                frequency VARCHAR, unit VARCHAR, url VARCHAR, filename VARCHAR,
                available BOOLEAN, metadata VARCHAR, archive_path VARCHAR,
                checksum VARCHAR, last_success VARCHAR
            );
            CREATE TABLE IF NOT EXISTS observations (
                series_id VARCHAR, day DATE, value DOUBLE, last_sync VARCHAR,
                PRIMARY KEY (series_id, day)
            );
            CREATE TABLE IF NOT EXISTS hourly_series (
                id VARCHAR PRIMARY KEY, station_id VARCHAR, parameter VARCHAR,
                unit VARCHAR, source_path VARCHAR,
                last_success VARCHAR
            );
            CREATE TABLE IF NOT EXISTS hourly_observations (
                series_id VARCHAR, observed_at TIMESTAMP, value DOUBLE,
                original_value VARCHAR, ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR,
                PRIMARY KEY (series_id, observed_at)
            );
            CREATE TABLE IF NOT EXISTS sync_runs (
                id VARCHAR PRIMARY KEY, started_at VARCHAR, finished_at VARCHAR,
                status VARCHAR, message VARCHAR
            );
            CREATE TABLE IF NOT EXISTS sync_items (
                id VARCHAR PRIMARY KEY, run_id VARCHAR, station_id VARCHAR,
                series_id VARCHAR, started_at VARCHAR, finished_at VARCHAR,
                status VARCHAR, url VARCHAR, inserted INTEGER, updated INTEGER,
                row_count INTEGER, checksum VARCHAR, archive_path VARCHAR,
                error VARCHAR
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
        # Hourly imports read the retained source files directly; no archive copy is needed.
        self.connection.execute("ALTER TABLE hourly_series DROP COLUMN IF EXISTS archive_path")
        self.connection.execute("""
            ALTER TABLE hourly_series ADD COLUMN IF NOT EXISTS time_basis VARCHAR
                DEFAULT 'unspecified wall-clock';
            ALTER TABLE hourly_series ADD COLUMN IF NOT EXISTS metadata VARCHAR;
            ALTER TABLE hourly_observations ADD COLUMN IF NOT EXISTS quality_flag VARCHAR;
            CREATE TABLE IF NOT EXISTS hourly_weather_chunks (
                station_id VARCHAR, start_at TIMESTAMP, end_at TIMESTAMP,
                url VARCHAR, checksum VARCHAR, last_success VARCHAR,
                PRIMARY KEY (station_id, start_at, end_at)
            );
        """)
        # Retain chunk provenance and observations, but no hourly weather archive references.
        self.connection.execute(
            "ALTER TABLE hourly_weather_chunks DROP COLUMN IF EXISTS archive_path")
        # Additive migration for databases created before user-controlled syncing.
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS catalog_available BOOLEAN DEFAULT true")
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS kind VARCHAR DEFAULT 'water'")
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS provider VARCHAR DEFAULT 'ehyd'")
        self.connection.execute("ALTER TABLE observations ADD COLUMN IF NOT EXISTS quality_flag VARCHAR")
        self.connection.execute("ALTER TABLE observations ADD COLUMN IF NOT EXISTS source_value DOUBLE")
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS prepared_datasets (
                river_id VARCHAR PRIMARY KEY, run_id VARCHAR, created_at VARCHAR,
                first_day DATE, last_day DATE, measurement_count INTEGER,
                day_count INTEGER, row_count BIGINT, missing_count BIGINT
            );
            CREATE TABLE IF NOT EXISTS weather_forecast_runs (
                river_id VARCHAR PRIMARY KEY, model_run TIMESTAMPTZ, synced_at TIMESTAMPTZ
            );
            CREATE TABLE IF NOT EXISTS weather_forecast_hours (
                river_id VARCHAR, station_id VARCHAR, valid_at TIMESTAMPTZ,
                precipitation DOUBLE, temperature DOUBLE,
                PRIMARY KEY (river_id, station_id, valid_at)
            );
            CREATE TABLE IF NOT EXISTS prepared_measurements (
                river_id VARCHAR, series_id VARCHAR, station_id VARCHAR, station_name VARCHAR,
                parameter VARCHAR, unit VARCHAR, frequency VARCHAR, kind VARCHAR,
                source_first_day DATE, source_last_day DATE,
                valid_count BIGINT, missing_count BIGINT,
                PRIMARY KEY (river_id, series_id)
            );
            CREATE TABLE IF NOT EXISTS prepared_observations (
                river_id VARCHAR, series_id VARCHAR, day DATE, value DOUBLE,
                quality_flag VARCHAR, source_value DOUBLE,
                PRIMARY KEY (river_id, series_id, day)
            );
        """)
        self._migrate_preparation()
        self.connection.execute("""
            ALTER TABLE prepared_observations ADD COLUMN IF NOT EXISTS fill_method VARCHAR;
            ALTER TABLE prepared_observations ADD COLUMN IF NOT EXISTS donor_station_ids VARCHAR[];
        """)
        self._identify_lamah_imports()
        self.connection.execute("ALTER TABLE discovery_runs ADD COLUMN IF NOT EXISTS catalog_version INTEGER DEFAULT 1")
        self._migrate_rivers()
        # Keep each download's date range, rather than borrowing current stored coverage.
        self.connection.execute("ALTER TABLE sync_items ADD COLUMN IF NOT EXISTS first_day DATE")
        self.connection.execute("ALTER TABLE sync_items ADD COLUMN IF NOT EXISTS last_day DATE")
        with self.transaction() as con:
            self._purge_unavailable_stations(con)
        # A local process restart cannot resume its old worker.
        self.connection.execute("""
            UPDATE sync_runs SET status='interrupted', finished_at=?, message=?
            WHERE status='running'
        """, [now(), "Application stopped before sync completed"])
        self.connection.execute("""
            UPDATE sync_items SET status='interrupted', finished_at=?
            WHERE status='running'
        """, [now()])
        self.connection.execute("""
            UPDATE discovery_runs SET status='interrupted', finished_at=?,
                message='Application stopped before discovery completed'
            WHERE status='running'
        """, [now()])
        self._remove_hourly_weather_archives()

    def _migrate_preparation(self):
        """Upgrade date-only snapshots atomically; legacy snapshots are daily."""
        columns = {row[1] for row in self.connection.execute(
            "PRAGMA table_info('prepared_datasets')").fetchall()}
        if "frequency" in columns:
            return
        with self.transaction() as con:
            for table in ("prepared_datasets", "prepared_measurements", "prepared_observations"):
                con.execute(f"ALTER TABLE {table} RENAME TO {table}_legacy")
            con.execute("""
                CREATE TABLE prepared_datasets (
                    river_id VARCHAR, frequency VARCHAR, run_id VARCHAR, created_at VARCHAR,
                    first_at TIMESTAMP, last_at TIMESTAMP, measurement_count INTEGER,
                    step_count BIGINT, row_count BIGINT, missing_count BIGINT, time_basis VARCHAR,
                    PRIMARY KEY (river_id, frequency)
                );
                CREATE TABLE prepared_measurements (
                    river_id VARCHAR, frequency VARCHAR, series_id VARCHAR,
                    station_id VARCHAR, station_name VARCHAR, parameter VARCHAR, unit VARCHAR,
                    kind VARCHAR, source_first_at TIMESTAMP, source_last_at TIMESTAMP,
                    valid_count BIGINT, missing_count BIGINT, time_basis VARCHAR,
                    PRIMARY KEY (river_id, frequency, series_id)
                );
                CREATE TABLE prepared_observations (
                    river_id VARCHAR, frequency VARCHAR, series_id VARCHAR,
                    observed_at TIMESTAMP, value DOUBLE, quality_flag VARCHAR,
                    source_value DOUBLE, original_value VARCHAR, ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR,
                    PRIMARY KEY (river_id, frequency, series_id, observed_at)
                );
                INSERT INTO prepared_datasets
                    SELECT river_id, 'daily', run_id, created_at, first_day, last_day,
                        measurement_count, day_count, row_count, missing_count, 'calendar date'
                    FROM prepared_datasets_legacy;
                INSERT INTO prepared_measurements
                    SELECT river_id, 'daily', series_id, station_id, station_name,
                        parameter, unit, kind, source_first_day, source_last_day,
                        valid_count, missing_count, 'calendar date'
                    FROM prepared_measurements_legacy;
                INSERT INTO prepared_observations
                    SELECT river_id, 'daily', series_id, day, value, quality_flag, source_value,
                        NULL, NULL, NULL, NULL FROM prepared_observations_legacy;
                DROP TABLE prepared_observations_legacy;
                DROP TABLE prepared_measurements_legacy;
                DROP TABLE prepared_datasets_legacy;
            """)

    def _identify_lamah_imports(self):
        """Label only imports verified against the retained LamaH manifest and source path."""
        from flowmorrow.hourly import lamah_metadata
        directory = self.directory / "hourly" / "extracted"
        manifest = directory / "station-manifest.csv"
        if not manifest.is_file():
            return
        try:
            with manifest.open(encoding="utf-8-sig", newline="") as stream:
                entries = list(csv.DictReader(stream))
            with self.transaction() as con:
                for row in entries:
                    metadata = lamah_metadata(row)
                    sid = row.get("ehyd_station_id")
                    if not metadata or row.get("filename") != f"{sid}-discharge-hourly.csv":
                        continue
                    series = con.execute(
                        "SELECT source_path, time_basis FROM hourly_series WHERE id=?",
                        [f"{sid}:discharge:hourly"]).fetchone()
                    if (series and series[0] and series[1] == "unspecified wall-clock"
                            and Path(series[0]).resolve() == (directory / row["filename"]).resolve()):
                        con.execute("UPDATE hourly_series SET time_basis='UTC', metadata=? WHERE id=?",
                                    [json.dumps(metadata), f"{sid}:discharge:hourly"])
        except (OSError, UnicodeError, csv.Error) as exc:
            warnings.warn(f"Could not identify retained LamaH imports: {exc}")

    def _remove_hourly_weather_archives(self):
        """Retry narrowly scoped legacy archive cleanup on every startup."""
        directory = self.directory
        for component in ("hourly", "weather", "raw"):
            directory = directory / component
            if directory.is_symlink() or directory.is_junction():
                warnings.warn(f"Skipping hourly weather archive cleanup through symlink: {directory}")
                return
        try:
            for path in directory.glob("*"):
                length = {".json": 64, ".tmp": 32}.get(path.suffix)
                if (length is not None and len(path.stem) == length
                        and all(c in "0123456789abcdef" for c in path.stem)
                        and not path.is_symlink() and path.is_file()):
                    path.unlink(missing_ok=True)
        except OSError as exc:
            warnings.warn(f"Could not remove legacy hourly weather archives; "
                          f"will retry on next startup: {exc}")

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
        """One atomic migration: retain legacy Gail choices, values and logs."""
        with self.transaction() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS rivers (
                    id VARCHAR PRIMARY KEY, label VARCHAR, basin_id VARCHAR,
                    lon DOUBLE, lat DOUBLE, zoom INTEGER
                );
                CREATE TABLE IF NOT EXISTS river_stations (
                    river_id VARCHAR, station_id VARCHAR,
                    sync_enabled BOOLEAN DEFAULT false,
                    discovered BOOLEAN DEFAULT true, manual BOOLEAN DEFAULT false,
                    PRIMARY KEY (river_id, station_id)
                );
                CREATE TABLE IF NOT EXISTS hourly_station_selections (
                    river_id VARCHAR, station_id VARCHAR,
                    PRIMARY KEY (river_id, station_id)
                );
            """)
            for river in RIVERS.values():
                con.execute("""
                    INSERT INTO rivers VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET label=excluded.label,
                        basin_id=excluded.basin_id, lon=excluded.lon,
                        lat=excluded.lat, zoom=excluded.zoom
                """, [river.id, river.label, river.basin_id, river.lon, river.lat, river.zoom])
            columns = {row[1] for row in con.execute("PRAGMA table_info('stations')").fetchall()}
            if "basin_id" in columns or "sync_enabled" in columns:
                selection = "coalesce(sync_enabled, false)" if "sync_enabled" in columns else "false"
                con.execute(f"""
                    INSERT INTO river_stations (river_id, station_id, sync_enabled)
                    SELECT 'gail', id, {selection} FROM stations
                    ON CONFLICT DO NOTHING
                """)
                for column in ("basin_id", "sync_enabled"):
                    if column in columns:
                        con.execute(f"ALTER TABLE stations DROP COLUMN {column}")
            for table in ("sync_runs", "discovery_runs"):
                con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS river_id VARCHAR DEFAULT 'gail'")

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
                if s.get("closed") or not s.get("catalog_available", True):
                    con.execute("UPDATE stations SET catalog_available=false WHERE id=?", [s["id"]])
            self._purge_unavailable_stations(con)
            stations = [s for s in stations
                        if not s.get("closed") and s.get("catalog_available", True)]
            # Reconcile membership, never global catalogue availability.
            scope = ""
            params = [river]
            if kinds:
                scope = " AND station_id IN (SELECT id FROM stations WHERE kind IN (" + ",".join("?" for _ in kinds) + "))"
                params.extend(kinds)
            con.execute("UPDATE river_stations SET discovered=false WHERE river_id=?" + scope, params)
            for s in stations:
                con.execute("""
                    INSERT INTO stations (id, name, watercourse, lon, lat, closed,
                        metadata, discovered_at, status, kind, provider)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unsynced', ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name, watercourse=excluded.watercourse,
                        lon=excluded.lon, lat=excluded.lat, closed=excluded.closed,
                        metadata=excluded.metadata,
                        discovered_at=excluded.discovered_at, catalog_available=true,
                        kind=excluded.kind, provider=excluded.provider
                """, [s["id"], s["name"], s["watercourse"], s["lon"], s["lat"],
                      s["closed"], json.dumps(s["metadata"]), now(),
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

    def save_series(self, station_id, series):
        with self.transaction() as con:
            con.execute("UPDATE series SET available=false WHERE station_id=?", [station_id])
            for s in series:
                con.execute("""
                    INSERT INTO series (id, station_id, parameter, frequency, unit,
                        url, filename, available) VALUES (?, ?, ?, ?, ?, ?, ?, true)
                    ON CONFLICT(id) DO UPDATE SET url=excluded.url,
                        filename=excluded.filename, available=true
                """, [s[k] for k in ("id", "station_id", "parameter", "frequency",
                                    "unit", "url", "filename")])

    def import_values(self, series, parsed, run_id, archive_path, checksum):
        """Atomically merge new dates and corrections, retaining absent dates."""
        frame = pd.DataFrame(parsed.observations, columns=["day", "value"])
        frame["quality_flag"] = [parsed.quality_flags.get(day) for day in frame["day"]]
        frame["source_value"] = [parsed.source_values.get(day, value)
                                 for day, value in parsed.observations]
        with self.transaction() as con:
            con.register("incoming", frame)
            try:
                counts = con.execute("""
                    SELECT count(*) FILTER (WHERE o.series_id IS NULL),
                           count(*) FILTER (WHERE o.series_id IS NOT NULL
                                            AND (o.value IS DISTINCT FROM i.value
                                                 OR o.quality_flag IS DISTINCT FROM i.quality_flag
                                                 OR o.source_value IS DISTINCT FROM i.source_value))
                    FROM incoming i LEFT JOIN observations o
                    ON o.series_id=? AND o.day=i.day
                """, [series["id"]]).fetchone()
                con.execute("""
                    INSERT INTO observations (series_id, day, value, last_sync, quality_flag, source_value)
                    SELECT ?, day, value, ?, quality_flag, source_value FROM incoming
                    ON CONFLICT (series_id, day) DO UPDATE SET
                        value=excluded.value, last_sync=excluded.last_sync,
                        quality_flag=excluded.quality_flag, source_value=excluded.source_value
                """, [series["id"], run_id])
                con.execute("""
                    UPDATE series SET metadata=?, archive_path=?, checksum=?,
                                      last_success=? WHERE id=?
                """, [json.dumps(parsed.metadata), str(archive_path), checksum,
                      now(), series["id"]])
            finally:
                con.unregister("incoming")
        return counts

    def stations(self, river="gail"):
        get_river(river)
        stations = self.query("""
            SELECT s.*, rs.river_id, rs.sync_enabled,
                (SELECT min(o.day) FROM observations o JOIN series r ON r.id=o.series_id
                 WHERE r.station_id=s.id AND r.parameter='discharge'
                 AND o.value IS NOT NULL) AS first_discharge,
                (SELECT max(o.day) FROM observations o JOIN series r ON r.id=o.series_id
                 WHERE r.station_id=s.id AND r.parameter='discharge'
                 AND o.value IS NOT NULL) AS last_discharge,
                (SELECT count(*) FROM series r WHERE r.station_id=s.id AND r.available
                 AND r.parameter='discharge') AS discharge_available,
                (SELECT max(last_success) FROM series r WHERE r.station_id=s.id)
                 AS last_success,
                (SELECT string_agg(parameter || ' (' || frequency || ')', ', '
                                   ORDER BY parameter, frequency)
                 FROM series r WHERE r.station_id=s.id AND r.available) AS measurements,
                (SELECT count(*) FROM observations o JOIN series r ON r.id=o.series_id
                 WHERE r.station_id=s.id) AS stored_rows
            FROM stations s JOIN river_stations rs ON rs.station_id=s.id
            WHERE rs.river_id=? ORDER BY s.watercourse, s.name
        """, [river])
        coverage = self.query("""
            SELECT r.id, r.station_id, r.parameter, r.frequency, r.unit,
                   CAST(min(o.day) AS VARCHAR) AS first_day,
                   CAST(max(o.day) AS VARCHAR) AS last_day,
                   CASE r.frequency
                       WHEN 'daily' THEN date_diff('day', min(o.day), max(o.day)) + 1
                       WHEN 'monthly' THEN date_diff('month', min(o.day), max(o.day)) + 1
                   END AS expected_values,
                   count(DISTINCT CASE WHEN r.frequency='monthly'
                         THEN date_trunc('month', o.day) ELSE o.day END) AS valid_values
            FROM series r
            JOIN river_stations rs ON rs.station_id=r.station_id
            LEFT JOIN observations o ON o.series_id=r.id AND o.value IS NOT NULL
            WHERE rs.river_id=?
            GROUP BY r.id, r.station_id, r.parameter, r.frequency, r.unit
            ORDER BY r.parameter, r.frequency, r.id
        """, [river])
        by_station = {station["id"]: [] for station in stations}
        for series in coverage:
            expected = series["expected_values"]
            missing = expected - series["valid_values"] if expected is not None else None
            series["missing_values"] = missing
            series["missing_percentage"] = 100 * missing / expected if expected else None
            by_station.setdefault(series["station_id"], []).append(series)
        for station in stations:
            station["downloaded_measurements"] = by_station[station["id"]]
        return stations

    def default_range(self, river="gail"):
        get_river(river)
        result = self.query("""
            SELECT max(o.day) AS day FROM observations o
            JOIN series s ON o.series_id=s.id
            JOIN river_stations rs ON rs.station_id=s.station_id
            WHERE rs.river_id=? AND s.parameter='discharge' AND o.value IS NOT NULL
        """, [river])[0]["day"]
        if result is None:
            result = self.query("""
                SELECT max(o.day) AS day FROM observations o
                JOIN series s ON o.series_id=s.id
                JOIN river_stations rs ON rs.station_id=s.station_id
                WHERE rs.river_id=? AND o.value IS NOT NULL
            """, [river])[0]["day"]
        return ((result - timedelta(days=364)).isoformat(), result.isoformat()) if result else (None, None)

    def chart_series(self, station_ids, parameter, start, end, river="gail"):
        get_river(river)
        if not station_ids or not start or not end:
            return []
        placeholders = ",".join("?" for _ in station_ids)
        return self.query(f"""
            SELECT s.id, s.frequency, s.unit, t.name, t.watercourse, o.day, o.value
            FROM series s JOIN stations t ON t.id=s.station_id
            JOIN observations o ON o.series_id=s.id
            JOIN river_stations rs ON rs.station_id=t.id
            WHERE s.station_id IN ({placeholders}) AND s.parameter=?
            AND o.day BETWEEN ? AND ? AND rs.river_id=? ORDER BY s.id, o.day
        """, [*station_ids, parameter, start, end, river])

    def daily_measurements(self, river="gail"):
        """Daily inputs and finite-reading coverage for the saved station selection."""
        get_river(river)
        rows = self.query("""
            SELECT s.id, s.station_id, s.parameter, s.unit, s.frequency, t.name, t.kind,
                CAST(min(o.day) FILTER (WHERE isfinite(o.value)) AS VARCHAR) AS first_day,
                CAST(max(o.day) FILTER (WHERE isfinite(o.value)) AS VARCHAR) AS last_day,
                count(o.day) FILTER (WHERE isfinite(o.value)) AS valid_count
            FROM series s JOIN stations t ON t.id=s.station_id
            JOIN river_stations rs ON rs.station_id=s.station_id
            LEFT JOIN observations o ON o.series_id=s.id
            WHERE rs.river_id=? AND rs.sync_enabled AND s.frequency='daily'
            GROUP BY s.id, s.station_id, s.parameter, s.unit, s.frequency, t.name, t.kind
            ORDER BY t.name, s.station_id, s.parameter, s.id
        """, [river])
        for row in rows:
            expected = ((date.fromisoformat(row["last_day"]) -
                         date.fromisoformat(row["first_day"])).days + 1
                        if row["first_day"] else None)
            row["missing_count"] = expected - row["valid_count"] if expected else None
            row["missing_percentage"] = 100 * row["missing_count"] / expected if expected else None
        return rows

    def preparation_measurements(self, river="gail", frequency="daily"):
        check_frequency(frequency)
        if frequency == "daily":
            return self.daily_measurements(river)
        get_river(river)
        rows = self.query("""
            SELECT s.id, s.station_id, s.parameter, s.unit, 'hourly' AS frequency,
                t.name, t.kind, coalesce(s.time_basis, 'unspecified wall-clock') AS time_basis,
                CAST(min(o.observed_at) FILTER (WHERE isfinite(o.value)) AS VARCHAR) AS first_day,
                CAST(max(o.observed_at) FILTER (WHERE isfinite(o.value)) AS VARCHAR) AS last_day,
                count(o.observed_at) FILTER (WHERE isfinite(o.value)) AS valid_count
            FROM hourly_series s JOIN stations t ON t.id=s.station_id
            JOIN hourly_station_selections hs ON hs.station_id=s.station_id
            JOIN river_stations rs ON rs.river_id=hs.river_id AND rs.station_id=hs.station_id
            LEFT JOIN hourly_observations o ON o.series_id=s.id
            WHERE hs.river_id=?
            GROUP BY s.id, s.station_id, s.parameter, s.unit, t.name, t.kind, s.time_basis
            ORDER BY t.name, s.station_id, s.parameter, s.id
        """, [river])
        for row in rows:
            expected = (step_count(datetime.fromisoformat(row["first_day"]),
                                   datetime.fromisoformat(row["last_day"]), frequency)
                        if row["first_day"] else None)
            row["missing_count"] = expected - row["valid_count"] if expected else None
            row["missing_percentage"] = 100 * row["missing_count"] / expected if expected else None
        return rows

    def prepared_chart_series(self, series_ids, start, end, river="gail", frequency="daily"):
        """Read the snapshot over inclusive calendar dates, including all hours of the last day."""
        get_river(river)
        check_frequency(frequency)
        if not series_ids or not start or not end:
            return []
        placeholders = ",".join("?" for _ in series_ids)
        return self.query(f"""
            SELECT m.series_id, m.station_id, m.station_name, m.parameter, m.unit,
                o.observed_at AS day, o.value
            FROM prepared_measurements m
            JOIN prepared_observations o
                ON o.river_id=m.river_id AND o.frequency=m.frequency AND o.series_id=m.series_id
            WHERE m.river_id=? AND m.frequency=? AND m.series_id IN ({placeholders})
                AND o.observed_at >= ?::TIMESTAMP AND o.observed_at < ?::TIMESTAMP + INTERVAL '1 day'
            ORDER BY m.series_id, o.observed_at
        """, [river, frequency, *series_ids, start[:10], end[:10]])

    def prepared_summary(self, river="gail", frequency="daily"):
        get_river(river)
        check_frequency(frequency)
        stamp_type = "DATE" if frequency == "daily" else "TIMESTAMP"
        with self.lock:
            rows = self.query(f"""
                SELECT river_id, frequency, run_id, created_at,
                    CAST(first_at::{stamp_type} AS VARCHAR) AS first_day,
                    CAST(last_at::{stamp_type} AS VARCHAR) AS last_day,
                    measurement_count, step_count, row_count, missing_count, time_basis
                FROM prepared_datasets WHERE river_id=? AND frequency=?
            """, [river, frequency])
            if not rows:
                return None
            summary = rows[0]
            summary["measurements"] = self.query("""
                SELECT series_id, station_id, station_name, kind, parameter, unit,
                    valid_count, missing_count
                FROM prepared_measurements WHERE river_id=? AND frequency=?
                ORDER BY station_name, parameter, series_id
            """, [river, frequency])
            return summary

    def prepare_measurements(self, series_ids, river="gail", run_id=None, report=None, frequency="daily"):
        """Atomically publish a river/frequency snapshot; never alter source observations."""
        get_river(river)
        check_frequency(frequency)
        ids = sorted(set(series_ids or []))
        run_id = run_id or uuid4().hex
        report = report or (lambda *args: None)
        report("validate", "running", f"Checking {len(ids)} selected {frequency} measurements…")
        with self.transaction() as con:
            # Validate and read sources under the same lock/transaction as publication.
            measurements = self.preparation_measurements(river, frequency)
            start, end = common_range(measurements, ids, frequency)
            chosen = [row for row in measurements if row["id"] in ids]
            steps = step_count(start, end, frequency)
            interval = "hour" if frequency == "hourly" else "day"
            basis = chosen[0].get("time_basis", "calendar date")
            report("validate", "completed",
                   f"{len(ids)} inputs · {start} → {end} · {steps:,} {interval}s in common · {basis}.")
            report("trim", "running", f"Trimming inputs and making missing {interval}s explicit…")
            placeholders = ",".join("?" for _ in ids)
            source_table = "hourly_series" if frequency == "hourly" else "series"
            observations = "hourly_observations" if frequency == "hourly" else "observations"
            stamp = "observed_at" if frequency == "hourly" else "day"
            originals = ("TRY_CAST(o.original_value AS DOUBLE), o.original_value, o.ckhs, o.qceq, o.qcol"
                         if frequency == "hourly" else
                         "o.source_value, NULL::VARCHAR, NULL::VARCHAR, NULL::VARCHAR, NULL::VARCHAR")
            con.execute(f"""
                CREATE TEMP TABLE preparation_stage AS
                SELECT s.id AS series_id, d.stamp AS observed_at,
                    CASE WHEN isfinite(o.value) THEN o.value ELSE NULL END AS value,
                    o.quality_flag, {originals},
                    NULL::VARCHAR AS fill_method, NULL::VARCHAR[] AS donor_station_ids
                FROM {source_table} s
                CROSS JOIN generate_series(?::TIMESTAMP, ?::TIMESTAMP, INTERVAL '1 {interval}') AS d(stamp)
                LEFT JOIN {observations} o ON o.series_id=s.id AND o.{stamp}=d.stamp
                WHERE s.id IN ({placeholders})
            """, [start, end, *ids])
            report("trim", "completed", f"{steps * len(ids):,} aligned rows.")
            report("fill", "running", "Filling hourly weather gaps…" if frequency == "hourly"
                   else "Daily gaps are preserved; no filling is applied.")
            if frequency == "hourly":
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
                con.execute(f"DELETE FROM {table} WHERE river_id=? AND frequency=?", [river, frequency])
            con.execute("""
                INSERT INTO prepared_datasets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [river, frequency, run_id, now(), start, end, len(ids), steps,
                  steps * len(ids), missing, basis])
            for row in chosen:
                valid, gaps = counts[row["id"]]
                con.execute("""
                    INSERT INTO prepared_measurements VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, [river, frequency, row["id"], row["station_id"], row["name"], row["parameter"],
                      row["unit"], row["kind"], row["first_day"],
                      row["last_day"], valid, gaps, basis])
            con.execute("""
                INSERT INTO prepared_observations (
                    river_id, frequency, series_id, observed_at, value, quality_flag,
                    source_value, original_value, ckhs, qceq, qcol, fill_method, donor_station_ids)
                SELECT ?, ?, * FROM preparation_stage
            """, [river, frequency])
            con.execute("DROP TABLE preparation_stage")
            summary = self.prepared_summary(river, frequency)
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

    def start_run(self, river="gail"):
        get_river(river)
        run_id = uuid4().hex
        self.execute("""INSERT INTO sync_runs
                     (id, started_at, finished_at, status, message, river_id)
                     VALUES (?, ?, NULL, 'running', ?, ?)""",
                     [run_id, now(), "Syncing selected stations…", river])
        return run_id

    def selected_stations(self, river="gail"):
        get_river(river)
        return self.query("""
            SELECT s.* FROM stations s JOIN river_stations rs ON rs.station_id=s.id
            WHERE rs.river_id=? AND rs.sync_enabled AND s.catalog_available ORDER BY s.id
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

    def enabled_ids(self, river="gail"):
        get_river(river)
        return [s["station_id"] for s in self.query("""
            SELECT station_id FROM river_stations
            WHERE river_id=? AND sync_enabled ORDER BY station_id
        """, [river])]

    def hourly_stations(self, river="gail"):
        """Catalogue rows for the Hourly tab with its own saved selections."""
        get_river(river)
        stations = self.query("""
            SELECT s.*, rs.river_id,
                   (hs.station_id IS NOT NULL) AS sync_enabled
            FROM stations s
            JOIN river_stations rs ON rs.station_id=s.id
            LEFT JOIN hourly_station_selections hs
              ON hs.river_id=rs.river_id AND hs.station_id=s.id
            WHERE rs.river_id=?
            ORDER BY s.watercourse, s.name
        """, [river])
        coverage = self.query("""
            SELECT h.id, h.station_id, h.parameter, h.unit, 'hourly' AS frequency,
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
        for station in stations:
            summaries = [row for row in coverage if row["station_id"] == station["id"]]
            for row in summaries:
                expected = row["expected_values"]
                row["missing_values"] = expected - row["valid_values"] if expected else None
                row["missing_percentage"] = (
                    100 * row["missing_values"] / expected if expected else None)
            station["downloaded_measurements"] = summaries
            station["measurements"] = ", ".join(
                f"{row['parameter']} (hourly)" for row in summaries)
            station["last_success"] = max(
                (row["last_success"] for row in summaries), default=None)
        return stations

    def import_hourly_values(self, station_id, values, source_path, metadata=None):
        """Publish one validated file atomically, retaining omitted timestamps."""
        series_id = f"{station_id}:discharge:hourly"
        with self.transaction() as con:
            if not con.execute("""
                SELECT 1 FROM stations
                WHERE id=? AND NOT closed AND catalog_available AND kind='water'
            """, [station_id]).fetchone():
                raise ValueError(f"Station {station_id} is no longer available")
            con.register("hourly_import_values", values)
            try:
                con.execute("""
                    INSERT INTO hourly_series
                        (id, station_id, parameter, unit, source_path, last_success, time_basis, metadata)
                    VALUES (?, ?, 'discharge', 'm³/s', ?, ?, ?, ?)
                    ON CONFLICT (id) DO UPDATE SET
                        source_path=excluded.source_path,
                        last_success=excluded.last_success,
                        time_basis=excluded.time_basis, metadata=excluded.metadata
                """, [series_id, station_id, str(source_path), now(),
                      "UTC" if metadata else "unspecified wall-clock",
                      json.dumps(metadata) if metadata else None])
                con.execute("""
                    INSERT INTO hourly_observations
                        (series_id, observed_at, value, original_value, ckhs, qceq, qcol)
                    SELECT ?, observed_at, value, original_value, ckhs, qceq, qcol
                    FROM hourly_import_values
                    ON CONFLICT (series_id, observed_at) DO UPDATE SET
                        value=excluded.value, original_value=excluded.original_value,
                        ckhs=excluded.ckhs, qceq=excluded.qceq, qcol=excluded.qcol
                """, [series_id])
            finally:
                con.unregister("hourly_import_values")

    def missing_hourly_weather_ranges(self, station_id, code, first, last):
        """Find absent timestamps; saved provider nulls are not absent observations."""
        from flowmorrow.providers.hourly_weather import DATASET

        return self.query("""
            WITH points AS (
                SELECT observed_at AS stamp FROM hourly_observations
                WHERE series_id=? AND observed_at BETWEEN ? AND ?
                UNION SELECT CAST(? AS TIMESTAMP) - INTERVAL 1 HOUR
                UNION SELECT CAST(? AS TIMESTAMP) + INTERVAL 1 HOUR
            ), intervals AS (
                SELECT stamp, lead(stamp) OVER (ORDER BY stamp) AS following FROM points
            )
            SELECT stamp + INTERVAL 1 HOUR AS first_hour,
                   following - INTERVAL 1 HOUR AS last_hour
            FROM intervals WHERE following > stamp + INTERVAL 1 HOUR
            ORDER BY stamp
        """, [f"{station_id}:{DATASET}:{code}", first.replace(tzinfo=None),
              last.replace(tzinfo=None), first.replace(tzinfo=None), last.replace(tzinfo=None)])

    def import_hourly_weather(self, chunk):
        """Publish validated weather parameters and provenance only in DuckDB."""
        from flowmorrow.providers.hourly_weather import DATASET, PRODUCTS

        sid = chunk["station_id"]
        success = now()
        checksum = hashlib.sha256(chunk["body"]).hexdigest()
        start = chunk["start"].replace(tzinfo=None)
        end = chunk["end"].replace(tzinfo=None)
        with self.transaction() as con:
            if not con.execute("""
                SELECT 1 FROM stations WHERE id=? AND kind='weather'
                    AND NOT closed AND catalog_available
            """, [sid]).fetchone():
                raise ValueError(f"Weather station {sid} is no longer available")
            for code, values in chunk["values"].items():
                series_id = f"{sid}:{DATASET}:{code}"
                parameter, unit = PRODUCTS[code]
                con.execute("""
                    INSERT INTO hourly_series
                        (id, station_id, parameter, unit, source_path, last_success,
                         time_basis, metadata)
                    VALUES (?, ?, ?, ?, ?, ?, 'UTC', ?)
                    ON CONFLICT (id) DO UPDATE SET
                        source_path=excluded.source_path, last_success=excluded.last_success,
                        time_basis=excluded.time_basis, metadata=excluded.metadata
                """, [series_id, sid, parameter, unit, chunk["url"], success,
                      json.dumps(chunk["metadata"], ensure_ascii=False)])
                con.register("hourly_weather_values", values)
                try:
                    con.execute("""
                        INSERT INTO hourly_observations
                            (series_id, observed_at, value, original_value, quality_flag)
                        SELECT ?, observed_at, value, original_value, quality_flag
                        FROM hourly_weather_values
                        ON CONFLICT (series_id, observed_at) DO UPDATE SET
                            value=excluded.value, original_value=excluded.original_value,
                            quality_flag=excluded.quality_flag
                    """, [series_id])
                finally:
                    con.unregister("hourly_weather_values")
            con.execute("""
                INSERT INTO hourly_weather_chunks
                    (station_id, start_at, end_at, url, checksum, last_success)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (station_id, start_at, end_at) DO UPDATE SET
                    url=excluded.url,
                    checksum=excluded.checksum, last_success=excluded.last_success
            """, [sid, start, end, chunk["url"], checksum, success])

    def hourly_enabled_ids(self, river="gail"):
        get_river(river)
        return [s["station_id"] for s in self.query("""
            SELECT hs.station_id FROM hourly_station_selections hs
            JOIN river_stations rs
              ON rs.river_id=hs.river_id AND rs.station_id=hs.station_id
            WHERE hs.river_id=? ORDER BY hs.station_id
        """, [river])]

    def apply_hourly_selection(self, station_ids, river="gail", kind=None):
        """Save Hourly choices without touching Daily or downloading data."""
        get_river(river)
        selected = set(station_ids)
        with self.lock:
            saved = set(self.hourly_enabled_ids(river))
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

    def apply_selection(self, station_ids, river="gail", kind=None):
        get_river(river)
        selected = set(station_ids)
        with self.lock:
            saved = set(self.enabled_ids(river))
            selected = self._validated_selection(selected, river, kind, saved)
            deselected = saved - selected
            with self.transaction() as con:
                con.execute("UPDATE river_stations SET sync_enabled=false WHERE river_id=?", [river])
                for sid in selected:
                    con.execute("UPDATE river_stations SET sync_enabled=true WHERE river_id=? AND station_id=?",
                        [river, sid])
            return len(deselected)

    def _validated_selection(self, selected, river, kind, saved):
        """Validate and merge table choices while the caller holds the lock."""
        stations = self.query("""
            SELECT s.id, s.kind, s.metadata FROM stations s
            JOIN river_stations rs ON rs.station_id=s.id WHERE rs.river_id=?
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

    @staticmethod
    def _purge_unavailable_stations(con):
        """Closed/unavailable stations must not persist, including dependent data."""
        inactive = "SELECT id FROM stations WHERE closed OR NOT catalog_available"
        con.execute(f"DELETE FROM observations WHERE series_id IN "
                    f"(SELECT id FROM series WHERE station_id IN ({inactive}))")
        con.execute(f"DELETE FROM hourly_weather_chunks WHERE station_id IN ({inactive})")
        con.execute(f"DELETE FROM hourly_observations WHERE series_id IN "
                    f"(SELECT id FROM hourly_series WHERE station_id IN ({inactive}))")
        for table in ("series", "sync_items", "river_stations",
                      "hourly_station_selections", "hourly_series"):
            con.execute(f"DELETE FROM {table} WHERE station_id IN ({inactive})")
        con.execute(f"DELETE FROM stations WHERE id IN ({inactive})")

    def reset_catchment(self, river="gail"):
        """Rebuild discovered links; retain all shared records and manual links."""
        get_river(river)
        with self.transaction() as con:
            con.execute("UPDATE river_stations SET discovered=false, sync_enabled=false WHERE river_id=?",
                        [river])
            con.execute("DELETE FROM river_stations WHERE river_id=? AND NOT manual", [river])
            con.execute("""
                DELETE FROM discovery_events WHERE run_id IN
                    (SELECT id FROM discovery_runs WHERE river_id=?)
            """, [river])
            con.execute("DELETE FROM discovery_runs WHERE river_id=?", [river])
            con.execute("DELETE FROM hourly_station_selections WHERE river_id=?", [river])

    def log_discovery(self, run_id, message):
        with self.transaction() as con:
            con.execute("INSERT INTO discovery_events VALUES (?, ?, ?, ?)",
                        [uuid4().hex, run_id, now(), message])
            con.execute("UPDATE discovery_runs SET message=? WHERE id=?", [message, run_id])

    def start_item(self, run_id, station_id, series=None):
        item_id = uuid4().hex
        self.execute("""
            INSERT INTO sync_items (id, run_id, station_id, series_id, started_at,
                                    status, url) VALUES (?, ?, ?, ?, ?, 'running', ?)
        """, [item_id, run_id, station_id, series["id"] if series else None,
              now(), series["url"] if series else None])
        return item_id

    def finish_item(self, item_id, status, error=None, inserted=0, updated=0,
                    row_count=0, checksum=None, archive_path=None, first_day=None, last_day=None):
        self.execute("""
            UPDATE sync_items SET finished_at=?, status=?, error=?, inserted=?,
                updated=?, row_count=?, checksum=?, archive_path=?, first_day=?, last_day=?
            WHERE id=?
        """, [now(), status, error, inserted, updated, row_count, checksum,
              str(archive_path) if archive_path else None, first_day, last_day, item_id])

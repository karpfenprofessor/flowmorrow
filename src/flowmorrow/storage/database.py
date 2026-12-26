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
from flowmorrow.storage.legacy_cleanup import retire_measurements
from flowmorrow.storage.model_cleanup import retire_models
from flowmorrow.storage.hourly_migration import (
    PREPARED_SCHEMA, migrate_hourly_preparation, prune_prepared_columns,
)
from flowmorrow.storage.lamah_measurements import SCHEMA as LAMAH_SCHEMA
from flowmorrow.storage import preparation as prepared_storage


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
        if self._has_table("hourly_series"):
            self.connection.execute("ALTER TABLE hourly_series DROP COLUMN IF EXISTS archive_path")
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
        self.connection.execute(prepared_storage.SCHEMA)
        prune_prepared_columns(self)
        # Snapshots contain copies, not foreign keys to the legacy source tables.
        # Never discard unexpected source rows left after the earlier cleanup.
        with self.transaction() as con:
            legacy = [table for table in ("hourly_observations", "hourly_series")
                      if self._has_table(table)]
            if not any(con.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in legacy):
                for table in legacy:
                    con.execute(f"DROP TABLE {table}")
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
            if self._has_table("hourly_series"):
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

    def _has_table(self, table):
        return bool(self.connection.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema='main' AND table_name=?",
            [table]).fetchone())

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

    def preparation_measurements(self, river="gail", target=None):
        return prepared_storage.inputs(self, river, target)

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
                    measurement_count, step_count, row_count, missing_count, time_basis,
                    target_station_id, source_type
                FROM prepared_datasets WHERE river_id=?
            """, [river])
            if not rows:
                return None
            summary = rows[0]
            summary["measurements"] = self.query("""
                SELECT series_id, station_id, station_name, kind, parameter, unit,
                    valid_count, missing_count, source_gauge_id, role, source_files
                FROM prepared_measurements WHERE river_id=?
                ORDER BY station_name, parameter, series_id
            """, [river])
            return summary

    def prepare_measurements(self, series_ids, river="gail", run_id=None, report=None,
                             *, target=None, start=None, end=None):
        return prepared_storage.prepare(self, series_ids, river, target, start, end, run_id, report)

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
        # Use the validated import inventory rather than rescanning millions of
        # wide source rows whenever the discovery UI polls station coverage.
        coverage = self.query("""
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
        """, [river])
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

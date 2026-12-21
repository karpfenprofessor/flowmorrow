"""Serialized, short DuckDB transactions shared by UI readers and sync worker."""

from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
from threading import RLock
from uuid import uuid4

import duckdb
import pandas as pd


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
                lon DOUBLE, lat DOUBLE, closed BOOLEAN, basin_id VARCHAR,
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
        # Additive migration for databases created before user-controlled syncing.
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS sync_enabled BOOLEAN DEFAULT false")
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS catalog_available BOOLEAN DEFAULT true")
        # Keep each download's date range, rather than borrowing current stored coverage.
        self.connection.execute("ALTER TABLE sync_items ADD COLUMN IF NOT EXISTS first_day DATE")
        self.connection.execute("ALTER TABLE sync_items ADD COLUMN IF NOT EXISTS last_day DATE")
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

    def save_stations(self, stations):
        with self.transaction() as con:
            ids = [s["id"] for s in stations]
            if not ids:
                raise ValueError("An empty discovery must not withdraw stored stations")
            placeholders = ",".join("?" for _ in ids)
            con.execute(f"UPDATE stations SET status='unavailable' WHERE id NOT IN ({placeholders})", ids)
            con.execute(f"UPDATE stations SET catalog_available=false WHERE id NOT IN ({placeholders})", ids)
            con.execute(f"UPDATE series SET available=false WHERE station_id NOT IN ({placeholders})", ids)
            for s in stations:
                con.execute("""
                    INSERT INTO stations (id, name, watercourse, lon, lat, closed,
                        basin_id, metadata, discovered_at, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unsynced')
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name, watercourse=excluded.watercourse,
                        lon=excluded.lon, lat=excluded.lat, closed=excluded.closed,
                        basin_id=excluded.basin_id, metadata=excluded.metadata,
                        discovered_at=excluded.discovered_at, catalog_available=true
                """, [s["id"], s["name"], s["watercourse"], s["lon"], s["lat"],
                      s["closed"], s["basin_id"], json.dumps(s["metadata"]), now()])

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
        """Atomic replacement of this complete source snapshot; no old revisions."""
        frame = pd.DataFrame(parsed.observations, columns=["day", "value"])
        with self.transaction() as con:
            con.register("incoming", frame)
            try:
                counts = con.execute("""
                    SELECT count(*) FILTER (WHERE o.series_id IS NULL),
                           count(*) FILTER (WHERE o.series_id IS NOT NULL
                                           AND o.value IS DISTINCT FROM i.value)
                    FROM incoming i LEFT JOIN observations o
                    ON o.series_id=? AND o.day=i.day
                """, [series["id"]]).fetchone()
                # Full successful snapshot is authoritative, including withdrawn dates.
                con.execute("DELETE FROM observations WHERE series_id=?", [series["id"]])
                con.execute("""
                    INSERT INTO observations SELECT ?, day, value, ? FROM incoming
                """, [series["id"], run_id])
                con.execute("""
                    UPDATE series SET metadata=?, archive_path=?, checksum=?,
                                      last_success=? WHERE id=?
                """, [json.dumps(parsed.metadata), str(archive_path), checksum,
                      now(), series["id"]])
            finally:
                con.unregister("incoming")
        return counts

    def stations(self):
        return self.query("""
            SELECT s.*,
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
            FROM stations s ORDER BY s.watercourse, s.name
        """)

    def default_range(self):
        result = self.query("""
            SELECT max(o.day) AS day FROM observations o
            JOIN series s ON o.series_id=s.id
            WHERE s.parameter='discharge' AND o.value IS NOT NULL
        """)[0]["day"]
        return ((result - timedelta(days=364)).isoformat(), result.isoformat()) if result else (None, None)

    def chart_series(self, station_ids, parameter, start, end):
        if not station_ids or not start or not end:
            return []
        placeholders = ",".join("?" for _ in station_ids)
        return self.query(f"""
            SELECT s.id, s.frequency, s.unit, t.name, t.watercourse, o.day, o.value
            FROM series s JOIN stations t ON t.id=s.station_id
            JOIN observations o ON o.series_id=s.id
            WHERE s.station_id IN ({placeholders}) AND s.parameter=?
            AND o.day BETWEEN ? AND ? ORDER BY s.id, o.day
        """, [*station_ids, parameter, start, end])

    def start_run(self):
        run_id = uuid4().hex
        self.execute("INSERT INTO sync_runs VALUES (?, ?, NULL, 'running', ?)",
                     [run_id, now(), "Syncing selected stations…"])
        return run_id

    def selected_stations(self):
        return self.query("""
            SELECT * FROM stations WHERE sync_enabled AND catalog_available ORDER BY id
        """)

    def enabled_ids(self):
        return [s["id"] for s in self.query("SELECT id FROM stations WHERE sync_enabled ORDER BY id")]

    def _archive_files(self, station_ids=None):
        """Only target this application's generated CSVs, never arbitrary paths."""
        pattern = re.compile(
            r"(\d+)-(?:discharge|water_level|water_temperature)-(?:daily|monthly)-[a-f0-9]{64}\.csv"
        )
        return [path for path in self.archives.glob("*.csv")
                if (match := pattern.fullmatch(path.name))
                and (station_ids is None or match[1] in station_ids)]

    @contextmanager
    def _remove_archives(self, station_ids=None):
        """Stage file removal so a database rollback can restore the CSVs."""
        staged = []
        try:
            for path in self._archive_files(station_ids):
                temporary = path.with_suffix(f".delete-{uuid4().hex}")
                path.replace(temporary)
                staged.append((path, temporary))
            yield
        except BaseException:
            for path, temporary in reversed(staged):
                temporary.replace(path)
            raise
        else:
            for _, temporary in staged:
                temporary.unlink(missing_ok=True)

    def apply_selection(self, station_ids):
        selected = set(station_ids)
        with self.lock:
            known = {s["id"] for s in self.query("SELECT id FROM stations")}
            if not selected <= known:
                raise ValueError("Selection contains unknown stations; refresh the table")
            deselected = set(self.enabled_ids()) - selected
            with self.transaction() as con:
                con.execute("UPDATE stations SET sync_enabled=false")
                for sid in selected:
                    con.execute("UPDATE stations SET sync_enabled=true WHERE id=?", [sid])
            return len(deselected)

    def reset_catchment(self):
        """Reset the supported Gail catalogue and all associated data and logs."""
        with self.lock, self._remove_archives(), self.transaction() as con:
            for table in ("observations", "sync_items", "sync_runs", "series",
                          "stations", "discovery_events", "discovery_runs"):
                con.execute(f"DELETE FROM {table}")

    def log_discovery(self, run_id, message):
        with self.transaction() as con:
            con.execute("INSERT INTO discovery_events VALUES (?, ?, ?, ?)",
                        [uuid4().hex, run_id, now(), message])
            con.execute("UPDATE discovery_runs SET message=? WHERE id=?", [message, run_id])

    def clear_measurements(self):
        with self.lock, self._remove_archives(), self.transaction() as con:
            con.execute("DELETE FROM observations")
            con.execute("DELETE FROM sync_items")
            con.execute("DELETE FROM sync_runs")
            con.execute("""
                UPDATE series SET metadata=NULL, archive_path=NULL,
                    checksum=NULL, last_success=NULL
            """)
            con.execute("""
                UPDATE stations SET status=CASE WHEN catalog_available
                    THEN 'unsynced' ELSE 'unavailable' END
            """)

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

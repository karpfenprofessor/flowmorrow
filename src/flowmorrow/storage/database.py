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

from flowmorrow.rivers import RIVERS, get_river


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
        self.connection.execute("ALTER TABLE stations ADD COLUMN IF NOT EXISTS catalog_available BOOLEAN DEFAULT true")
        self._migrate_rivers()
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

    def save_stations(self, stations, river="gail"):
        get_river(river)
        with self.transaction() as con:
            ids = [s["id"] for s in stations]
            if not ids:
                raise ValueError("An empty discovery must not withdraw stored stations")
            # Reconcile membership, never global catalogue availability.
            con.execute("UPDATE river_stations SET discovered=false WHERE river_id=?", [river])
            for s in stations:
                con.execute("""
                    INSERT INTO stations (id, name, watercourse, lon, lat, closed,
                        metadata, discovered_at, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unsynced')
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name, watercourse=excluded.watercourse,
                        lon=excluded.lon, lat=excluded.lat, closed=excluded.closed,
                        metadata=excluded.metadata,
                        discovered_at=excluded.discovered_at, catalog_available=true
                """, [s["id"], s["name"], s["watercourse"], s["lon"], s["lat"],
                      s["closed"], json.dumps(s["metadata"]), now()])
                con.execute("""
                    INSERT INTO river_stations (river_id, station_id) VALUES (?, ?)
                    ON CONFLICT (river_id, station_id) DO UPDATE SET discovered=true
                """, [river, s["id"]])
            con.execute("DELETE FROM river_stations WHERE river_id=? AND NOT discovered AND NOT manual",
                        [river])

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

    def stations(self, river="gail"):
        get_river(river)
        return self.query("""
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

    def default_range(self, river="gail"):
        get_river(river)
        result = self.query("""
            SELECT max(o.day) AS day FROM observations o
            JOIN series s ON o.series_id=s.id
            JOIN river_stations rs ON rs.station_id=s.station_id
            WHERE rs.river_id=? AND s.parameter='discharge' AND o.value IS NOT NULL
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

    def enabled_ids(self, river="gail"):
        get_river(river)
        return [s["station_id"] for s in self.query("""
            SELECT station_id FROM river_stations
            WHERE river_id=? AND sync_enabled ORDER BY station_id
        """, [river])]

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

    def apply_selection(self, station_ids, river="gail"):
        get_river(river)
        selected = set(station_ids)
        with self.lock:
            known = {s["station_id"] for s in self.query(
                "SELECT station_id FROM river_stations WHERE river_id=?", [river])}
            if not selected <= known:
                raise ValueError("Selection contains unknown stations; refresh the table")
            deselected = set(self.enabled_ids(river)) - selected
            with self.transaction() as con:
                con.execute("UPDATE river_stations SET sync_enabled=false WHERE river_id=?", [river])
                for sid in selected:
                    con.execute("UPDATE river_stations SET sync_enabled=true WHERE river_id=? AND station_id=?",
                                [river, sid])
            return len(deselected)

    def reset_catchment(self, river="gail"):
        """Rebuild discovered links; retain all shared records and manual links."""
        get_river(river)
        with self.transaction() as con:
            con.execute("UPDATE river_stations SET discovered=false, sync_enabled=false WHERE river_id=?",
                        [river])
            con.execute("DELETE FROM river_stations WHERE river_id=? AND NOT manual", [river])
            con.execute("""DELETE FROM discovery_events WHERE run_id IN
                        (SELECT id FROM discovery_runs WHERE river_id=?)""", [river])
            con.execute("DELETE FROM discovery_runs WHERE river_id=?", [river])

    def log_discovery(self, run_id, message):
        with self.transaction() as con:
            con.execute("INSERT INTO discovery_events VALUES (?, ?, ?, ?)",
                        [uuid4().hex, run_id, now(), message])
            con.execute("UPDATE discovery_runs SET message=? WHERE id=?", [message, run_id])

    def clear_measurements(self, river="gail"):
        """Clear exclusively linked measurements, retaining shared station data."""
        get_river(river)
        with self.lock:
            members = self.query("""
                SELECT station_id, (SELECT count(*) FROM river_stations other
                    WHERE other.station_id=rs.station_id) AS memberships
                FROM river_stations rs WHERE river_id=?
            """, [river])
            exclusive = [s["station_id"] for s in members if s["memberships"] == 1]
            with self._remove_archives(exclusive), self.transaction() as con:
                for sid in exclusive:
                    con.execute("""DELETE FROM observations WHERE series_id IN
                                (SELECT id FROM series WHERE station_id=?)""", [sid])
                    con.execute("""
                        UPDATE series SET metadata=NULL, archive_path=NULL,
                            checksum=NULL, last_success=NULL WHERE station_id=?
                    """, [sid])
                    con.execute("""UPDATE stations SET status=CASE WHEN catalog_available
                                THEN 'unsynced' ELSE 'unavailable' END WHERE id=?""", [sid])
                con.execute("""DELETE FROM sync_items WHERE run_id IN
                            (SELECT id FROM sync_runs WHERE river_id=?)""", [river])
                con.execute("DELETE FROM sync_runs WHERE river_id=?", [river])
            return {"cleared": len(exclusive), "shared_retained": len(members) - len(exclusive)}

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

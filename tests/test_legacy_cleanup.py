"""Destructive migration regressions, always using temporary data directories."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings

import duckdb

from flowmorrow.storage.database import Database
from flowmorrow.storage.legacy_cleanup import MIGRATION, SOURCE_TABLES, retire_measurements
from flowmorrow.storage.hourly_migration import RETIRED_TABLES
from helpers import station, weather_station, legacy_sources
from test_training import seed_snapshot


class LegacyCleanupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.db = Database(directory.name)
        legacy_sources(self.db)
        self.addCleanup(lambda: self.db.close())

    def legacy_fixture(self):
        """Simulate an existing pre-retirement installation, including orphan archives."""
        self.db.execute("DELETE FROM app_migrations")
        self.db.execute("ALTER TABLE river_stations ADD COLUMN sync_enabled BOOLEAN DEFAULT false")
        self.db.execute("ALTER TABLE hourly_series ADD COLUMN source_path VARCHAR")
        self.db.save_stations([station(), weather_station()])
        self.db.apply_selection(["1", "geosphere:1"])
        self.db.save_stations([station()], "isel")
        self.db.apply_selection(["1"], "isel")
        self.db.execute("UPDATE river_stations SET sync_enabled=true")
        self.db.execute("""
            CREATE TABLE series (id VARCHAR, station_id VARCHAR, frequency VARCHAR, archive_path VARCHAR);
            CREATE TABLE observations (series_id VARCHAR, day DATE, value DOUBLE);
            CREATE TABLE hourly_weather_chunks (station_id VARCHAR, start_at TIMESTAMP, end_at TIMESTAMP);
            CREATE TABLE sync_runs (id VARCHAR, status VARCHAR);
            CREATE TABLE sync_items (id VARCHAR, run_id VARCHAR, series_id VARCHAR);
            INSERT INTO series (id, station_id, frequency, archive_path)
                VALUES ('daily', '1', 'daily', 'C:/outside/do-not-delete.csv');
            INSERT INTO observations (series_id, day, value) VALUES ('daily', '2024-01-01', 1);
            INSERT INTO hourly_series (id, station_id, source_path)
                VALUES ('q', '1', 'C:/outside/source.csv'), ('rain', 'geosphere:1', 'https://example.test');
            INSERT INTO hourly_observations (series_id, observed_at, value)
                VALUES ('q', '2024-01-01', 2), ('rain', '2024-01-01', 3);
            INSERT INTO hourly_weather_chunks (station_id, start_at, end_at)
                VALUES ('geosphere:1', '2024-01-01', '2024-01-02');
            INSERT INTO sync_runs (id, status) VALUES ('sync', 'success');
            INSERT INTO sync_items (id, run_id, series_id) VALUES ('item', 'sync', 'daily');
            INSERT INTO discovery_runs (id, river_id, status) VALUES ('discovery', 'gail', 'success');
            INSERT INTO discovery_events (id, run_id, message) VALUES ('event', 'discovery', 'found stations');
            INSERT INTO weather_forecast_runs VALUES (
                'gail', '2024-01-01 00:00:00+00', '2024-01-01 00:00:00+00');
            INSERT INTO weather_forecast_hours VALUES (
                'gail', 'geosphere:1', '2024-01-01 00:00:00+00', 1, 2);
        """)
        seed_snapshot(self.db, hours=3)
        generated = [
            f"csv/1-discharge-daily-{'a' * 64}.csv",
            f"csv/2-water_temperature-monthly-{'b' * 64}.csv",
            f"csv/geosphere-1-weather-daily-{'c' * 64}.json",
            f"csv/{'d' * 32}.tmp",
            f"hourly/weather/raw/{'e' * 64}.json",
            f"hourly/weather/raw/{'f' * 32}.tmp",
            "hourly/extracted/1-discharge-hourly.csv",
            "hourly/extracted/999-discharge-hourly.csv",
            "hourly/extracted/station-manifest.csv",
        ]
        retained = [
            "csv/personal.csv", "csv/notes.json", "hourly/extracted/notes.txt",
            "hourly/extracted/custom.csv", "hourly/weather/raw/notes.json",
            "catchments/901870010.geojson", "models/gail/hourly/1/notes.json",
        ]
        for relative in generated + retained:
            path = self.directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture", encoding="utf-8")
        return generated, retained

    def reopen(self):
        self.db.close()
        self.db = Database(self.directory)

    def test_startup_removes_all_sources_flags_and_known_files_but_keeps_snapshots(self):
        generated, retained = self.legacy_fixture()
        tables = ("stations", "river_stations", "hourly_station_selections", "prepared_datasets",
                  "prepared_measurements", "prepared_observations", "discovery_runs",
                  "discovery_events", "weather_forecast_runs", "weather_forecast_hours")
        def snapshot(table, legacy=False):
            selection = "*"
            if table == "river_stations" and legacy:
                selection = "* EXCLUDE(sync_enabled)"
            elif table == "weather_forecast_runs":
                selection = "* REPLACE (CAST(model_run AS VARCHAR) AS model_run, " \
                            "CAST(synced_at AS VARCHAR) AS synced_at)"
            elif table == "weather_forecast_hours":
                selection = "* REPLACE (CAST(valid_at AS VARCHAR) AS valid_at)"
            return self.db.query(f"SELECT {selection} FROM {table}")
        before = {t: snapshot(t, legacy=True) for t in tables}
        self.reopen()
        for table in SOURCE_TABLES:
            if table in (*RETIRED_TABLES, "hourly_series", "hourly_observations"):
                self.assertEqual(self.db.query("SELECT table_name FROM information_schema.tables "
                                              "WHERE table_name=?", [table]), [])
            else:
                self.assertEqual(self.db.query(f"SELECT count(*) AS n FROM {table}"), [{"n": 0}], table)
        columns = self.db.query("PRAGMA table_info('river_stations')")
        self.assertNotIn("sync_enabled", [c["name"] for c in columns])
        for table, rows in before.items():
            after = snapshot(table)
            self.assertEqual(rows, after, table)
        for relative in generated:
            self.assertFalse((self.directory / relative).exists(), relative)
        for relative in retained:
            self.assertEqual((self.directory / relative).read_text(encoding="utf-8"), "fixture")
        self.assertEqual(self.db.selected_station_ids(), ["1", "geosphere:1"])
        self.assertEqual(self.db.selected_station_ids("isel"), ["1"])

    def test_migration_is_one_time_and_does_not_remove_later_data_or_files(self):
        self.legacy_fixture()
        self.reopen()
        legacy_sources(self.db)
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('future', '1')")
        path = self.directory / "hourly/extracted/1-discharge-hourly.csv"
        path.write_text("future importer")
        self.reopen()
        self.assertEqual(self.db.query("SELECT id FROM hourly_series"), [{"id": "future"}])
        self.assertEqual(path.read_text(), "future importer")

    def test_failed_file_deletion_retries_without_reclearing_database(self):
        generated, _ = self.legacy_fixture()
        blocked = self.directory / generated[0]
        unlink = Path.unlink
        def fail_one(path, *args, **kwargs):
            if path == blocked:
                raise PermissionError("locked")
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail_one), warnings.catch_warnings(record=True) as caught:
            self.reopen()
        self.assertTrue(any("will retry" in str(w.message) for w in caught))
        self.assertTrue(blocked.exists())
        self.assertFalse(self.db.query("SELECT completed FROM app_migrations WHERE id=?", [MIGRATION])[0]["completed"])
        legacy_sources(self.db)
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('future', '1')")
        self.reopen()
        self.assertFalse(blocked.exists())
        self.assertEqual(self.db.query("SELECT id FROM hourly_series"), [{"id": "future"}])
        self.assertEqual(self.db.query("SELECT * FROM legacy_cleanup_files"), [])
        self.assertTrue(self.db.query("SELECT completed FROM app_migrations WHERE id=?", [MIGRATION])[0]["completed"])

    def test_database_failure_rolls_back_cleanup_and_leaves_files_untouched(self):
        generated, _ = self.legacy_fixture()
        original = self.db.transaction
        @contextmanager
        def fail_commit():
            with original() as con:
                yield con
                raise RuntimeError("simulate failed publication")
        with patch.object(self.db, "transaction", fail_commit), self.assertRaises(RuntimeError):
            retire_measurements(self.db)
        self.assertEqual(len(self.db.query("SELECT * FROM observations")), 1)
        self.assertEqual(self.db.query("SELECT * FROM app_migrations"), [])
        self.assertIn("sync_enabled", [c["name"] for c in self.db.query("PRAGMA table_info('river_stations')")])
        self.assertTrue(all((self.directory / relative).exists() for relative in generated))
        retire_measurements(self.db)
        self.assertFalse(self.db.query("SELECT * FROM observations"))

    def test_linked_directory_is_never_traversed(self):
        generated, _ = self.legacy_fixture()
        junction = Path.is_junction
        def mock_junction(path):
            return path == self.directory / "hourly" or junction(path)
        with patch.object(Path, "is_junction", mock_junction), warnings.catch_warnings(record=True):
            self.reopen()
        self.assertFalse((self.directory / generated[0]).exists())
        self.assertTrue((self.directory / "hourly/extracted/1-discharge-hourly.csv").exists())

    def test_pending_inventory_cannot_delete_unrelated_paths(self):
        self.legacy_fixture()
        retire_measurements(self.db)
        path = self.directory / "models/gail/hourly/1/notes.json"
        self.db.execute("UPDATE app_migrations SET completed=false")
        self.db.execute("INSERT INTO legacy_cleanup_files VALUES ('models/gail/hourly/1/notes.json')")
        with self.assertRaises(ValueError):
            retire_measurements(self.db)
        self.assertEqual(path.read_text(), "fixture")

    def test_symlinked_file_is_not_deleted(self):
        self.legacy_fixture()
        target = self.directory / "personal.txt"
        target.write_text("keep")
        link = self.directory / f"csv/7-discharge-daily-{'0' * 64}.csv"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("Creating symlinks requires OS permission")
        self.reopen()
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_text(), "keep")

    def test_old_single_river_database_upgrades_without_daily_choices_or_readings(self):
        self.db.close()
        with TemporaryDirectory() as old_directory:
            connection = duckdb.connect(str(Path(old_directory) / "flowmorrow.duckdb"))
            connection.execute("""
                CREATE TABLE stations (
                    id VARCHAR PRIMARY KEY, name VARCHAR, watercourse VARCHAR, lon DOUBLE, lat DOUBLE,
                    closed BOOLEAN, metadata VARCHAR, discovered_at VARCHAR, status VARCHAR,
                    basin_id VARCHAR, sync_enabled BOOLEAN
                );
                INSERT INTO stations VALUES ('1', 'Old station', 'Gail', 13, 47, false, '{}',
                    NULL, 'synced', '901870010', true);
                CREATE TABLE observations (
                    series_id VARCHAR, day DATE, value DOUBLE, last_sync VARCHAR,
                    PRIMARY KEY (series_id, day)
                );
                INSERT INTO observations VALUES ('old-q', '2024-01-01', 3, NULL);
            """)
            connection.close()
            old = Database(old_directory)
            try:
                self.assertEqual([s["id"] for s in old.catchment_stations()], ["1"])
                self.assertEqual(old.selected_station_ids(), [])
                self.assertFalse(old.query("SELECT table_name FROM information_schema.tables "
                                           "WHERE table_name='observations'"))
                self.assertNotIn("sync_enabled", [r["name"] for r in old.query("PRAGMA table_info('stations')")])
            finally:
                old.close()
        self.db = Database(self.directory)

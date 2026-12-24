"""Upgrade populated frequency-scoped databases without invalidating saved models."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import duckdb

from flowmorrow.forecasting.evaluation import replay
from flowmorrow.forecasting.training import TrainingManager, load_model, saved_model
from flowmorrow.storage.database import Database
from flowmorrow.storage.hourly_migration import (
    MIGRATION, PREPARED_TABLES, RETIRED_TABLES, migrate_hourly_preparation,
)
from flowmorrow.storage.legacy_cleanup import MIGRATION as CLEANUP_MIGRATION
from test_training import seed_snapshot


def frequency_schema(database):
    """Recreate the previous composite keys, defaults and frequency discriminator."""
    keys = {
        "prepared_datasets": ("river_id", "frequency"),
        "prepared_measurements": ("river_id", "frequency", "series_id"),
        "prepared_observations": ("river_id", "frequency", "series_id", "observed_at"),
    }
    with database.transaction() as con:
        for table in PREPARED_TABLES:
            columns = con.execute(f"PRAGMA table_info('{table}')").fetchall()
            con.execute(f"ALTER TABLE {table} RENAME TO {table}_fixture")
            definitions = ["frequency VARCHAR DEFAULT 'hourly'"] + [
                f"{row[1]} {row[2]}" for row in columns]
            definitions.append(f"PRIMARY KEY ({', '.join(keys[table])})")
            con.execute(f"CREATE TABLE {table} ({', '.join(definitions)})")
            names = ", ".join(row[1] for row in columns)
            con.execute(f"INSERT INTO {table} ({names}) SELECT {names} FROM {table}_fixture")
            con.execute(f"DROP TABLE {table}_fixture")
        con.execute("DELETE FROM app_migrations WHERE id=?", [MIGRATION])


class HourlySchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.db = Database(directory.name)
        self.addCleanup(lambda: self.db.close())

    def reopen(self):
        self.db.close()
        self.db = Database(self.directory)

    def snapshots(self):
        return {table: self.db.query(
            f"SELECT * FROM {table} ORDER BY ALL") for table in PREPARED_TABLES}

    def seed_old(self):
        seed_snapshot(self.db, hours=4)
        self.db.execute("""
            UPDATE prepared_observations SET quality_flag='20', original_value='-999',
                source_value=-999, ckhs='1', qceq='2', qcol='3',
                fill_method='station_copy', donor_station_ids=['geosphere:2']
            WHERE series_id='temp' AND observed_at='2024-01-01 01:00:00'
        """)
        before = self.snapshots()
        frequency_schema(self.db)
        for table in PREPARED_TABLES:
            self.db.execute(f"INSERT INTO {table} SELECT * REPLACE ('daily' AS frequency) "
                            f"FROM {table} WHERE frequency='hourly'")
            self.db.execute(f"INSERT INTO {table} SELECT * REPLACE ('isel' AS river_id) "
                            f"FROM {table} WHERE frequency='daily'")
        for table in RETIRED_TABLES:
            self.db.execute(f"CREATE TABLE {table} (legacy VARCHAR)")
            self.db.execute(f"INSERT INTO {table} VALUES ('obsolete')")
        return before

    def test_completed_cleanup_upgrade_preserves_hourly_and_deletes_daily_only_rivers(self):
        before = self.seed_old()
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('future', '1')")
        source = self.directory / "hourly/extracted/1-discharge-hourly.csv"
        source.parent.mkdir(parents=True)
        source.write_text("added after earlier cleanup")
        for _ in range(2):
            self.reopen()
            self.assertEqual(self.snapshots(), before)
            self.assertIsNone(self.db.prepared_summary("isel"))
            self.assertEqual(self.db.prepared_summary()["run_id"], "fixture")
            self.assertEqual(self.db.query("SELECT id FROM hourly_series"), [{"id": "future"}])
            self.assertEqual(source.read_text(), "added after earlier cleanup")
            self.assertEqual(self.db.query("SELECT column_name FROM information_schema.columns "
                                          "WHERE column_name='frequency'"), [])
            tables = {r["table_name"] for r in self.db.query(
                "SELECT table_name FROM information_schema.tables")}
            self.assertFalse(set(RETIRED_TABLES) & tables)
        with self.assertRaises(duckdb.ConstraintException):
            self.db.execute("INSERT INTO prepared_datasets (river_id) VALUES ('gail')")

    def test_database_that_skipped_previous_release_runs_both_upgrades(self):
        before = self.seed_old()
        self.db.execute("DELETE FROM app_migrations WHERE id=?", [CLEANUP_MIGRATION])
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('old-q', '1')")
        self.reopen()
        self.assertEqual(self.snapshots(), before)
        self.assertEqual(self.db.query("SELECT * FROM hourly_series"), [])
        self.assertEqual(self.db.query("SELECT completed FROM app_migrations WHERE id=?",
                                      [CLEANUP_MIGRATION]), [{"completed": True}])

    def test_failed_upgrade_rolls_back_table_rebuild_and_can_retry(self):
        self.seed_old()
        before = self.snapshots()
        original = self.db.transaction
        @contextmanager
        def fail_commit():
            with original() as con:
                yield con
                raise RuntimeError("simulated failure")
        with patch.object(self.db, "transaction", fail_commit), self.assertRaises(RuntimeError):
            migrate_hourly_preparation(self.db)
        self.assertEqual(self.snapshots(), before)
        self.assertEqual(self.db.query("SELECT * FROM series"), [{"legacy": "obsolete"}])
        self.assertEqual(self.db.query("SELECT * FROM app_migrations WHERE id=?", [MIGRATION]), [])
        self.reopen()
        self.assertEqual(self.db.query("SELECT count(*) AS n FROM prepared_datasets"), [{"n": 1}])
        self.assertIsNone(self.db.prepared_summary("isel"))

    def test_older_hourly_schema_without_fill_columns_keeps_readings(self):
        self.seed_old()
        self.db.execute("ALTER TABLE prepared_observations DROP COLUMN fill_method")
        self.db.execute("ALTER TABLE prepared_observations DROP COLUMN donor_station_ids")
        self.reopen()
        rows = self.db.query("SELECT * FROM prepared_observations")
        self.assertEqual(len(rows), 16)
        self.assertTrue(all(r["fill_method"] is None and r["donor_station_ids"] is None for r in rows))

    def test_completed_schema_migration_does_not_repeat_destructive_steps(self):
        seed_snapshot(self.db, hours=4)
        before = self.snapshots()
        # A later integration's table must not be dropped by rerunning this upgrade.
        self.db.execute("CREATE TABLE series (future_data VARCHAR)")
        self.db.execute("INSERT INTO series VALUES ('keep')")
        self.reopen()
        self.assertEqual(self.snapshots(), before)
        self.assertEqual(self.db.query("SELECT * FROM series"), [{"future_data": "keep"}])

    def test_existing_model_files_and_replay_survive_frequency_removal(self):
        # Isolate the older hourly migration from the separate model retirement.
        from helpers import fixture_drainage
        fixture_drainage(self)
        seed_snapshot(self.db)
        manager = TrainingManager(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            manager.start("gail", "212647", "fixture", background=False)
        manifest = saved_model(self.db, "gail", "212647")
        self.assertIsNotNone(manifest)
        model = Path(manifest["model_path"])
        manifest_path = model.parent / "current.json"
        files = model.read_bytes(), manifest_path.read_bytes()
        before = replay(self.db, "gail", "212647", manifest["model_file"], "2024-01-04 05:00:00")
        frequency_schema(self.db)
        self.reopen()
        load_model(self.db, "gail", "212647")
        after = replay(self.db, "gail", "212647", manifest["model_file"], "2024-01-04 05:00:00")
        self.assertEqual((model.read_bytes(), manifest_path.read_bytes()), files)
        self.assertEqual(self.db.prepared_summary()["run_id"], "fixture")
        np.testing.assert_array_equal(before["predicted"], after["predicted"])

"""Prepared snapshot compatibility and retirement of empty legacy source tables."""

from pathlib import Path
from contextlib import contextmanager
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb

from flowmorrow.storage.database import Database
from flowmorrow.storage.hourly_migration import (
    LEAN_MIGRATION, PREPARED_SCHEMA, RETIRED_PREPARED_COLUMNS, prune_prepared_columns,
)
from helpers import legacy_sources, legacy_preparation_columns, lamah_preparation_fixture
from test_training import seed_snapshot


class PreparationMigrationTests(unittest.TestCase):
    def test_fresh_schema_has_no_retired_metadata_or_per_series_time_basis(self):
        with TemporaryDirectory() as directory:
            for _ in range(2):
                db = Database(directory)
                try:
                    for table, columns in RETIRED_PREPARED_COLUMNS.items():
                        actual = {r["name"] for r in db.query(f"PRAGMA table_info('{table}')")}
                        self.assertFalse(set(columns) & actual)
                    self.assertIn("time_basis", {r["name"] for r in db.query(
                        "PRAGMA table_info('prepared_datasets')")})
                    self.assertEqual(db.query("SELECT completed FROM app_migrations WHERE id=?",
                                              [LEAN_MIGRATION]), [{"completed": True}])
                finally:
                    db.close()

    def test_old_hourly_values_survive_but_retired_metadata_is_removed(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            seed_snapshot(db, hours=3)
            db.execute("""
                UPDATE prepared_observations SET ckhs='original'
            """)
            old = {t: db.query(f"SELECT * FROM {t} ORDER BY ALL") for t in (
                "prepared_datasets", "prepared_measurements", "prepared_observations")}
            legacy_preparation_columns(db)
            db.execute("""
                UPDATE prepared_observations SET fill_method='station_copy',
                    donor_station_ids=['geosphere:2'], quality_flag='20',
                    original_value='old', source_value=-999;
                UPDATE prepared_measurements SET source_first_at='1981-01-01',
                    source_last_at='2017-12-31', time_basis='UTC';
            """)
            # Simulate the exact pre-LamaH preparation schema.
            db.execute("""
                ALTER TABLE prepared_datasets DROP COLUMN target_station_id;
                ALTER TABLE prepared_datasets DROP COLUMN source_type;
                ALTER TABLE prepared_measurements DROP COLUMN source_gauge_id;
                ALTER TABLE prepared_measurements DROP COLUMN role;
                ALTER TABLE prepared_measurements DROP COLUMN source_files;
                ALTER TABLE prepared_observations DROP COLUMN import_run_id;
            """)
            legacy_sources(db)
            db.close()
            for _ in range(2):
                db = Database(directory)
                try:
                    for table, rows in old.items():
                        self.assertEqual(db.query(f"SELECT * FROM {table} ORDER BY ALL"), rows)
                    self.assertEqual(db.prepared_summary()["source_type"], "legacy")
                    for table, columns in RETIRED_PREPARED_COLUMNS.items():
                        actual = {r["name"] for r in db.query(f"PRAGMA table_info('{table}')")}
                        self.assertFalse(set(columns) & actual)
                    self.assertFalse(db._has_table("hourly_series"))
                    self.assertFalse(db._has_table("hourly_observations"))
                finally:
                    db.close()

    def test_lean_upgrade_preserves_lamah_snapshots_imports_and_other_tables(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            lamah_preparation_fixture(db)
            for river in ("gail", "isel"):
                db.prepare_measurements(["lamah:10:qobs", "lamah:10:swe"], river, target="1")
            tables = [r["table_name"] for r in db.query(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
            ) if r["table_name"] != "app_migrations"]
            before = {t: db.query(f"SELECT * FROM {t} ORDER BY ALL") for t in tables}
            legacy_preparation_columns(db)
            db.execute("""
                UPDATE prepared_observations SET fill_method='zero_fallback', source_value=123;
                UPDATE prepared_measurements SET source_first_at='1981-01-01', time_basis='UTC';
            """)
            db.close()
            for _ in range(2):
                db = Database(directory)
                try:
                    actual_tables = {r["table_name"] for r in db.query(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
                    ) if r["table_name"] != "app_migrations"}
                    self.assertEqual(actual_tables, set(before))
                    for table, rows in before.items():
                        self.assertEqual(db.query(f"SELECT * FROM {table} ORDER BY ALL"), rows, table)
                    self.assertEqual(db.query("SELECT completed FROM app_migrations WHERE id=?",
                                              [LEAN_MIGRATION]), [{"completed": True}])
                finally:
                    db.close()

    def test_failed_column_pruning_rolls_back_and_can_retry(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            try:
                seed_snapshot(db, hours=3)
                legacy_preparation_columns(db)
                db.execute("""
                    UPDATE prepared_observations SET fill_method='station_copy',
                        donor_station_ids=['geosphere:2'], source_value=99
                """)
                before = db.query("SELECT * FROM prepared_observations ORDER BY ALL")
                original = db.transaction

                @contextmanager
                def fail_commit():
                    with original() as con:
                        yield con
                        raise RuntimeError("simulated failure")

                with patch.object(db, "transaction", fail_commit), self.assertRaises(RuntimeError):
                    prune_prepared_columns(db)
                self.assertEqual(db.query("SELECT * FROM prepared_observations ORDER BY ALL"), before)
                self.assertEqual(db.query("SELECT * FROM app_migrations WHERE id=?",
                                           [LEAN_MIGRATION]), [])
                prune_prepared_columns(db)
                rows = db.query("SELECT * FROM prepared_observations ORDER BY ALL")
                self.assertEqual(rows, [{k: v for k, v in r.items()
                                        if k not in RETIRED_PREPARED_COLUMNS["prepared_observations"]}
                                       for r in before])
            finally:
                db.close()

    def test_completed_column_pruning_does_not_repeat_and_older_migration_does_not_readd_fields(self):
        from flowmorrow.storage.hourly_migration import migrate_hourly_preparation

        with TemporaryDirectory() as directory:
            db = Database(directory)
            try:
                seed_snapshot(db, hours=3)
                # A future integration's same-named field must not be deleted.
                db.execute("ALTER TABLE prepared_observations ADD COLUMN fill_method VARCHAR")
                db.execute("UPDATE prepared_observations SET fill_method='future'")
                migrate_hourly_preparation(db)
                prune_prepared_columns(db)
                self.assertEqual(db.query("SELECT DISTINCT fill_method FROM prepared_observations"),
                                 [{"fill_method": "future"}])
                db.execute("ALTER TABLE prepared_observations DROP COLUMN fill_method")
                migrate_hourly_preparation(db)
                self.assertNotIn("fill_method", {r["name"] for r in db.query(
                    "PRAGMA table_info('prepared_observations')")})
            finally:
                db.close()

    def test_nonempty_legacy_sources_are_not_deleted_after_completed_cleanup(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            legacy_sources(db)
            db.execute("INSERT INTO hourly_series (id) VALUES ('keep')")
            db.execute("INSERT INTO hourly_observations (series_id, observed_at, value) "
                       "VALUES ('keep', '2024-01-01', 42)")
            db.close()
            for _ in range(2):
                db = Database(directory)
                try:
                    self.assertEqual(db.query("SELECT id FROM hourly_series"), [{"id": "keep"}])
                    self.assertEqual(db.query("SELECT value FROM hourly_observations"), [{"value": 42}])
                finally:
                    db.close()

    def test_legacy_date_only_daily_snapshots_are_deleted_and_migration_is_repeatable(self):
        with TemporaryDirectory() as directory:
            con = duckdb.connect(str(Path(directory) / "flowmorrow.duckdb"))
            con.execute("""
                CREATE TABLE prepared_datasets (
                    river_id VARCHAR PRIMARY KEY, run_id VARCHAR, created_at VARCHAR,
                    first_day DATE, last_day DATE, measurement_count INTEGER,
                    day_count INTEGER, row_count BIGINT, missing_count BIGINT
                );
            """)
            con.execute(PREPARED_SCHEMA)
            con.execute("""
                INSERT INTO prepared_datasets VALUES
                    ('gail', 'old', '2024-01-01', '2024-01-01', '2024-01-02', 1, 2, 2, 0)
            """)
            con.close()
            for _ in range(2):
                db = Database(directory)
                try:
                    self.assertIsNone(db.prepared_summary())
                    self.assertEqual(db.query("SELECT * FROM prepared_observations"), [])
                finally:
                    db.close()

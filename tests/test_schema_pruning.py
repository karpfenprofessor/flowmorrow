"""Retired catalogue fields are removed without resetting existing installations."""

from contextlib import contextmanager
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flowmorrow.storage.database import Database
from flowmorrow.storage.schema_diagram import read_schema
from helpers import station, weather_station, legacy_sources
from test_training import seed_snapshot


class SchemaPruningTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.db = Database(self.directory)
        self.addCleanup(lambda: self.db.close())

    def reopen(self):
        self.db.close()
        self.db = Database(self.directory)

    def add_retired_schema(self):
        legacy_sources(self.db)
        self.db.execute("""
            ALTER TABLE stations ADD COLUMN closed BOOLEAN DEFAULT false;
            ALTER TABLE stations ADD COLUMN status VARCHAR DEFAULT 'discovered';
            ALTER TABLE stations ADD COLUMN discovered_at VARCHAR;
            ALTER TABLE hourly_series ADD COLUMN source_path VARCHAR;
            ALTER TABLE hourly_series ADD COLUMN metadata VARCHAR;
            CREATE TABLE rivers (id VARCHAR PRIMARY KEY, label VARCHAR);
            INSERT INTO rivers VALUES ('gail', 'Gail');
        """)

    def assert_pruned(self):
        schema = read_schema(self.db.connection)
        self.assertNotIn("rivers", schema)
        self.assertFalse({"closed", "status", "discovered_at"} &
                         {column["name"] for column in schema["stations"]})
        self.assertFalse({"source_path", "metadata"} &
                         {column["name"] for column in schema.get("hourly_series", [])})

    def snapshot(self):
        schema = read_schema(self.db.connection)
        return {
            table: self.db.query(
                "SELECT " + ", ".join(
                    f"CAST({column['name']} AS VARCHAR) AS {column['name']}"
                    if column["type"] == "TIMESTAMPTZ" else column["name"]
                    for column in columns
                ) + f" FROM {table} ORDER BY ALL"
            )
            for table, columns in schema.items()
        }

    def test_fresh_schema_and_repeated_startup(self):
        self.assert_pruned()
        before = read_schema(self.db.connection)
        self.reopen()
        self.assertEqual(read_schema(self.db.connection), before)

    def test_upgrade_preserves_data_and_visibility_until_rediscovery(self):
        legacy_sources(self.db)
        seed_snapshot(self.db, hours=3)
        for river in ("gail", "isel"):
            self.db.save_stations([station(), station("2"), station("3"), weather_station()], river)
            self.db.apply_selection(["1", "2", "geosphere:1"], river)
        self.db.execute("""
            UPDATE river_stations SET manual=true;
            INSERT INTO hourly_series (id, station_id, parameter, unit, time_basis)
                VALUES ('source', '1', 'discharge', 'm³/s', 'UTC');
            INSERT INTO hourly_observations (series_id, observed_at, value, original_value)
                VALUES ('source', '2024-01-01', 2, '2');
            INSERT INTO discovery_runs (id, river_id, status)
                VALUES ('saved', 'gail', 'success');
            INSERT INTO discovery_events (id, run_id, message)
                VALUES ('event', 'saved', 'Found station');
            INSERT INTO weather_forecast_runs VALUES (
                'gail', '2024-01-01 00:00:00+00', '2024-01-01 00:00:00+00');
            INSERT INTO weather_forecast_hours VALUES (
                'gail', 'geosphere:1', '2024-01-01 00:00:00+00', 1, 2);
        """)
        # Capture every table, including preparation provenance and migration markers.
        before = self.snapshot()
        self.add_retired_schema()
        self.db.execute("UPDATE stations SET closed=true WHERE id='1'")
        self.db.execute("UPDATE stations SET closed=NULL WHERE id='3'")
        self.db.execute("UPDATE stations SET catalog_available=false WHERE id='2'")
        for row in before["stations"]:
            if row["id"] in ("1", "2", "3"):
                row["catalog_available"] = False
        for _ in range(2):
            self.reopen()
            self.assert_pruned()
            after = self.snapshot()
            for table, rows in before.items():
                with self.subTest(table=table):
                    self.assertEqual(after[table], rows)
            for river in ("gail", "isel"):
                self.assertEqual(self.db.selected_station_ids(river), ["geosphere:1"])
                self.assertEqual([s["id"] for s in self.db.catchment_stations(river)],
                                 ["geosphere:1"])
        closed = station()
        closed["metadata"]["aufgelassen"] = "2021"
        self.db.save_stations([closed, station("2"), station("3"), weather_station()])
        self.assertEqual(self.db.selected_station_ids(), ["1", "2", "geosphere:1"])

    def test_failed_visibility_update_rolls_back_and_can_retry(self):
        self.db.save_stations([station()])
        self.add_retired_schema()
        self.db.execute("UPDATE stations SET closed=true")
        original = self.db.transaction

        @contextmanager
        def fail_commit():
            with original() as con:
                yield con
                raise RuntimeError("simulated failure")

        with patch.object(self.db, "transaction", fail_commit), self.assertRaises(RuntimeError):
            self.db._prune_retired_schema()
        self.assertIn("rivers", read_schema(self.db.connection))
        self.assertEqual(self.db.query("SELECT closed, catalog_available FROM stations"),
                         [{"closed": True, "catalog_available": True}])
        self.reopen()
        self.assert_pruned()
        self.assertEqual(self.db.query("SELECT catalog_available FROM stations"),
                         [{"catalog_available": False}])

    def test_failed_column_drop_keeps_visibility_and_can_retry(self):
        self.db.save_stations([station()])
        self.add_retired_schema()
        self.db.execute("UPDATE stations SET closed=true")
        original = self.db.transaction
        calls = 0

        @contextmanager
        def fail_ddl_commit():
            nonlocal calls
            calls += 1
            with original() as con:
                yield con
                if calls == 2:
                    raise RuntimeError("simulated DDL failure")

        with patch.object(self.db, "transaction", fail_ddl_commit), self.assertRaises(RuntimeError):
            self.db._prune_retired_schema()
        self.assertIn("rivers", read_schema(self.db.connection))
        self.assertEqual(self.db.query("SELECT closed, catalog_available FROM stations"),
                         [{"closed": True, "catalog_available": False}])
        self.assertEqual(self.db.catchment_stations(), [])
        self.reopen()
        self.assert_pruned()
        self.assertEqual(self.db.catchment_stations(), [])

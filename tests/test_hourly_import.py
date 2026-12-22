"""Offline hourly file import, migration and callback regression tests."""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb

from flowmorrow.app import create_app
from flowmorrow.app.hourly import _table_outputs
from flowmorrow.hourly import HourlyImporter, parse_hourly
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_app import find
from test_history import FakeClient, station
from test_hourly import callback


HEADER = "YYYY;MM;DD;hh;mm;qobs;ckhs;qceq;qcol\n"


class HourlyImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), station("2")], "gail")
        self.db.save_stations([station("1"), station("3")], "isel")
        self.directory = Path(self.temp.name) / "hourly" / "extracted"
        self.directory.mkdir(parents=True)
        self.manifest([
            ("gail", "1", "extracted"), ("gail", "2", "no_exact_gauge_id_match"),
            ("isel", "1", "extracted"), ("isel", "3", "extracted"),
        ])
        self.file("1", [
            "2023;1;1;0;0;1.5;1;0;0",
            "2023;1;1;1;0;-999;2;3;4",
            "2023;1;1;3;0;2.5;1;0;0",
        ])
        self.file("3", ["2023;1;1;0;0;7;1;0;0"])
        self.importer = HourlyImporter(self.db)

    def manifest(self, rows):
        with (self.directory / "station-manifest.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["river", "ehyd_station_id", "status", "filename", "discharge_unit"])
            for river, sid, status in rows:
                writer.writerow([river, sid, status, f"{sid}-discharge-hourly.csv", "m3/s"])

    def file(self, sid, rows):
        path = self.directory / f"{sid}-discharge-hourly.csv"
        path.write_text(HEADER + "\n".join(rows) + "\n", encoding="utf-8")
        return path

    def test_import_summaries_original_flags_scope_and_daily_isolation(self):
        result = self.importer.run("gail")
        self.assertIn("imported 1 file(s)", result)
        self.assertIn("2: skipped", result)
        self.assertEqual(self.db.query("SELECT * FROM series"), [])
        self.assertEqual(self.db.query("SELECT * FROM observations"), [])
        self.assertEqual(self.db.enabled_ids(), [])
        self.assertEqual(self.db.hourly_enabled_ids(), [])
        rows = self.db.query("SELECT * FROM hourly_observations ORDER BY observed_at")
        self.assertEqual(len(rows), 3)
        self.assertIsNone(rows[1]["value"])
        self.assertEqual([rows[1][k] for k in ("original_value", "ckhs", "qceq", "qcol")],
                         ["-999", "2", "3", "4"])
        summaries = self.db.hourly_stations("gail")[0]["downloaded_measurements"]
        summary = summaries[0]
        self.assertEqual(summary["expected_values"], 4)
        self.assertEqual(summary["missing_values"], 2)
        self.assertEqual(summary["missing_percentage"], 50)
        self.assertEqual(summary["first_day"], "2023-01-01 00:00:00")
        self.assertEqual(summary["last_day"], "2023-01-01 03:00:00")
        # A shared station reuses the same imported observations in both rivers.
        self.assertEqual(self.db.hourly_stations("isel")[0]["downloaded_measurements"], summaries)
        self.assertEqual(self.db.query("SELECT station_id FROM hourly_series"), [{"station_id": "1"}])
        ui_rows = _table_outputs(self.db.hourly_stations())[0]
        self.assertIn("50.0%", ui_rows[0]["measurement_completeness"])
        self.assertTrue(ui_rows[0]["last_success"])
        self.assertEqual(ui_rows[1]["measurements"], "No imported hourly data")

    def test_reimport_corrections_and_omissions_and_deselection(self):
        self.importer.run("gail")
        self.importer.run("gail")
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 3)
        self.file("1", ["2023;1;1;0;0;9;9;8;7", "2023;1;1;4;0;4;1;0;0"])
        self.importer.run("gail")
        rows = self.db.query("SELECT * FROM hourly_observations ORDER BY observed_at")
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["value"], 9)
        self.assertEqual(rows[0]["ckhs"], "9")
        self.assertEqual(rows[2]["value"], 2.5)
        self.db.apply_hourly_selection(["1"])
        self.db.apply_hourly_selection([])
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 4)

    def test_failures_preserve_stored_readings_and_continue_other_files(self):
        self.importer.run("isel")
        previous = self.db.query("SELECT * FROM hourly_series WHERE station_id='1'")
        readings = self.db.query(
            "SELECT * FROM hourly_observations WHERE series_id='1:discharge:hourly' "
            "ORDER BY observed_at")
        self.file("1", ["2023;2;30;0;0;9;1;0;0"])
        self.file("3", ["2023;1;1;0;0;8;1;0;0"])
        result = self.importer.run("isel")
        self.assertIn("1: failed; previous data retained", result)
        self.assertIn("3: imported", result)
        self.assertEqual(self.db.query("SELECT * FROM hourly_series WHERE station_id='1'"), previous)
        self.assertEqual(self.db.query(
            "SELECT * FROM hourly_observations WHERE series_id='1:discharge:hourly' "
            "ORDER BY observed_at"), readings)
        self.assertEqual(self.db.query(
            "SELECT value FROM hourly_observations WHERE series_id='3:discharge:hourly'"),
            [{"value": 8}])

    def test_database_failure_rolls_back_without_modifying_source_files(self):
        self.importer.run("gail")
        previous = self.db.query("SELECT * FROM hourly_series")
        readings = self.db.query("SELECT * FROM hourly_observations ORDER BY observed_at")
        self.db.execute("""
            CREATE UNIQUE INDEX hourly_unique_value ON hourly_observations(value)
        """)
        # Duplicate values at distinct timestamps fail after the series update.
        self.file("1", ["2023;1;1;0;0;8;1;0;0", "2023;1;1;4;0;8;1;0;0"])
        source = self.directory / "1-discharge-hourly.csv"
        content = source.read_bytes()
        self.assertIn("failed", self.importer.run("gail"))
        self.assertEqual(self.db.query("SELECT * FROM hourly_series"), previous)
        self.assertEqual(self.db.query(
            "SELECT * FROM hourly_observations ORDER BY observed_at"), readings)
        self.assertEqual(source.read_bytes(), content)
        self.assertFalse((self.directory.parent / "archives").exists())

    def test_successful_imports_read_sources_directly_without_creating_archives(self):
        source = self.directory / "1-discharge-hourly.csv"
        content = source.read_bytes()
        files = set(Path(self.temp.name).rglob("*"))
        with patch("flowmorrow.hourly.parse_hourly", wraps=parse_hourly) as parse:
            self.assertIn("imported 1", self.importer.run("gail"))
        parse.assert_called_once_with(source)
        self.assertIn("imported 1", self.importer.run("gail"))
        self.assertEqual(source.read_bytes(), content)
        self.assertEqual(set(Path(self.temp.name).rglob("*")), files)
        self.assertFalse((self.directory.parent / "archives").exists())
        row = self.db.query("SELECT * FROM hourly_series")[0]
        self.assertEqual(row["source_path"], str(source))
        self.assertNotIn("archive_path", row)

    def test_missing_manifest_unknown_stations_missing_files_and_path_escape(self):
        (self.directory / "station-manifest.csv").unlink()
        self.assertIn("failed", self.importer.run("gail"))
        self.manifest([("gail", "99", "extracted"), ("gail", "2", "extracted")])
        result = self.importer.run("gail")
        self.assertIn("99: skipped", result)
        self.assertIn("2: failed", result)
        text = (self.directory / "station-manifest.csv").read_text()
        (self.directory / "station-manifest.csv").write_text(
            text.replace("2-discharge-hourly.csv", "../outside.csv"))
        self.assertIn("Unexpected filename", self.importer.run("gail"))
        self.assertEqual(self.db.query("SELECT * FROM hourly_series"), [])

    def test_invalid_csv_rejected(self):
        for rows in (
            ["2023;1;1;0;0;1;1;0;0", "2023;1;1;0;0;2;1;0;0"],
            ["2023;1;1;0;30;1;1;0;0"],
            ["2023;1;1;24;0;1;1;0;0"],
            ["2023;1;1;0.5;0;1;1;0;0"],
            ["2023;1;1;0;0;inf;1;0;0"],
            ["2023;1;1;0;0;bad;1;0;0"],
            [],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                parse_hourly(self.file("1", rows))
        values = parse_hourly(self.file("1", ["2023;1;1;0;0;;1;0;0"]))
        self.assertTrue(values["value"].isna().all())

    def test_all_missing_import_and_gap_correction(self):
        self.file("1", ["2023;1;1;0;0;;1;0;0", "2023;1;1;2;0;-999;1;0;0"])
        self.assertIn("imported 1", self.importer.run("gail"))
        row = _table_outputs(self.db.hourly_stations())[0][0]
        self.assertIn("No valid readings", row["downloaded_measurements"])
        self.assertIn("No valid readings", row["measurement_completeness"])
        self.file("1", ["2023;1;1;0;0;1;1;0;0", "2023;1;1;2;0;2;1;0;0"])
        self.importer.run("gail")
        self.file("1", ["2023;1;1;1;0;3;1;0;0"])
        self.importer.run("gail")
        coverage = self.db.hourly_stations()[0]["downloaded_measurements"][0]
        self.assertEqual(coverage["missing_values"], 0)
        # An explicit missing correction replaces the value; omitted hours remain.
        self.file("1", ["2023;1;1;1;0;-999;1;0;0"])
        self.importer.run("gail")
        coverage = self.db.hourly_stations()[0]["downloaded_measurements"][0]
        self.assertEqual(coverage["missing_values"], 1)

    def test_duplicate_manifest_and_concurrent_import_are_rejected(self):
        self.manifest([("gail", "1", "extracted"), ("gail", "1", "extracted")])
        self.assertIn("Duplicate station IDs", self.importer.run("gail"))
        self.assertEqual(self.db.query("SELECT * FROM hourly_series"), [])
        self.importer.lock.acquire()
        try:
            self.assertIn("already running", self.importer.run("gail"))
        finally:
            self.importer.lock.release()

    def test_import_button_and_database_refresh_and_river_log_isolation(self):
        app = create_app(self.db, SyncManager(self.db, lambda: FakeClient()))
        self.assertIsNotNone(find(app.layout, "hourly-import-button"))
        self.assertEqual(self.db.query("SELECT * FROM hourly_series"), [])
        with patch("flowmorrow.app.hourly.set_props") as notify:
            # Dash assigns a generated output key to callbacks using set_props.
            entry = next(v for v in app.callback_map.values()
                         if any(i["id"] == "hourly-import-button" for i in v["inputs"]))
            entry["callback"].__wrapped__(1, "gail")
        result = notify.call_args.args[1]["data"]
        self.assertEqual(result["river"], "gail")
        self.assertIn("imported 1 file", result["log"])
        with patch("flowmorrow.app.hourly.set_props") as notify:
            entry["callback"].__wrapped__(2, "gail")
        self.assertNotEqual(notify.call_args.args[1]["data"]["id"], result["id"])
        log = callback(app, "hourly-import-log.children")
        self.assertEqual(log(result, "isel"), "")
        self.assertEqual(log(result, "gail"), result["log"])
        rows = callback(app, "hourly-water-stations-table.data")([], "gail", result)[0]
        self.assertIn("discharge (hourly)", rows[0]["measurements"])
        self.assertIn("2023-01-01 03:00:00", rows[0]["downloaded_measurements"])

    def test_closed_station_purge_and_restart(self):
        self.importer.run("gail")
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 3)
        self.db.execute("UPDATE stations SET closed=true WHERE id='1'")
        with self.db.transaction() as con:
            self.db._purge_unavailable_stations(con)
        self.assertEqual(self.db.query("SELECT * FROM hourly_series"), [])
        self.assertEqual(self.db.query("SELECT * FROM hourly_observations"), [])


class HourlyMigrationTests(unittest.TestCase):
    def test_archive_column_removed_without_losing_hourly_or_daily_data(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            db.save_stations([station("1")])
            db.execute("ALTER TABLE hourly_series ADD COLUMN archive_path VARCHAR")
            db.execute("""
                INSERT INTO hourly_series
                (id, station_id, parameter, unit, source_path, last_success, archive_path)
                VALUES ('1:discharge:hourly', '1', 'discharge', 'm³/s',
                        'hourly/extracted/1-discharge-hourly.csv', '2026-12-22', 'old.csv')
            """)
            db.execute("""
                INSERT INTO hourly_observations
                    (series_id, observed_at, value, original_value, ckhs, qceq, qcol) VALUES
                ('1:discharge:hourly', TIMESTAMP '2023-01-01 00:00:00', 1.5, '1.5', '1', '0', '0')
            """)
            db.execute("""
                INSERT INTO series (id, station_id, archive_path)
                VALUES ('daily', '1', 'csv/daily.csv')
            """)
            db.execute("""
                INSERT INTO observations (series_id, day, value)
                VALUES ('daily', DATE '2023-01-01', 2)
            """)
            hourly = db.query("SELECT * EXCLUDE (archive_path) FROM hourly_series")
            readings = db.query("SELECT * FROM hourly_observations")
            db.close()
            # Opening twice verifies that the migration is idempotent.
            for _ in range(2):
                db = Database(directory)
                try:
                    self.assertEqual(db.query("SELECT * FROM hourly_series"), hourly)
                    self.assertEqual(db.query("SELECT * FROM hourly_observations"), readings)
                    self.assertEqual(db.query("SELECT archive_path FROM series"),
                                     [{"archive_path": "csv/daily.csv"}])
                    self.assertEqual(db.query("SELECT value FROM observations"), [{"value": 2}])
                finally:
                    db.close()

    def test_existing_database_gains_hourly_tables_without_changing_daily(self):
        with TemporaryDirectory() as directory:
            connection = duckdb.connect(str(Path(directory) / "flowmorrow.duckdb"))
            connection.execute("""
                CREATE TABLE observations (
                    series_id VARCHAR, day DATE, value DOUBLE, last_sync VARCHAR,
                    PRIMARY KEY (series_id, day)
                );
                INSERT INTO observations VALUES ('old', DATE '2020-01-01', 2, NULL);
            """)
            connection.close()
            db = Database(directory)
            try:
                self.assertEqual(db.query("SELECT value FROM observations"), [{"value": 2}])
                self.assertEqual(db.query("SELECT * FROM hourly_observations"), [])
            finally:
                db.close()

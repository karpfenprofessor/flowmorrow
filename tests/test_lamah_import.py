"""Offline local LamaH import, atomicity, provenance and action-card coverage."""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.lamah_import import LamaHImportManager
from flowmorrow.storage.database import Database
from flowmorrow.storage.lamah_measurements import (
    CALENDAR, WEATHER_COLUMNS, import_lamah_b,
)
from helpers import callback, find, station


class LamaHImportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Database(temporary.name)
        self.addCleanup(lambda: self.db.close())
        self.source = Path(temporary.name) / "lamah-ce"
        self.db.save_stations([station("1"), station("2"), station("9")])
        self.db.save_stations([station("1"), station("3")], "isel")
        self.db.apply_selection(["1"])
        self.write("gauges/attributes/Gauge_attributes.csv",
                   ["ID", "govnr", "country"], [[10, 1, "AUT"], [20, 2, "AUT"], [30, 3, "AUT"]])
        for gauge in (10, 20, 30):
            self.discharge(gauge)
            self.weather(gauge)

    def write(self, name, columns, rows):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(columns)
            writer.writerows(rows)
        return path

    def discharge(self, gauge, values=(1.25, -999, 3.5), hours=(0, 1, 3)):
        return self.write(f"gauges/discharge/hourly/ID_{gauge}.csv",
                          [*CALENDAR, "qobs", "ckhs", "qceq", "qcol"],
                          [[2000, 1, 1, hour, 0, value, "1", "0", "7"]
                           for hour, value in zip(hours, values)])

    def weather(self, gauge, values=None):
        values = values or [-8.5, -19.7, -0.1, 0.5, 0.73, 4.2, 0.6,
                            1194.9, 0, 24, 76116, -0.1, 0.2, 0.28, 0.35]
        return self.write(f"incremental/weather/hourly/ID_{gauge}.csv",
                          [*CALENDAR, "DOY", "HOD", *WEATHER_COLUMNS],
                          [[2000, 1, 1, hour, 0, 1, hour, *values] for hour in range(4)])

    def data(self):
        return {table: self.db.query(f"SELECT * FROM {table} ORDER BY ALL")
                for table in ("lamah_gauges", "lamah_discharge_hourly", "lamah_b_weather_hourly",
                              "prepared_datasets", "prepared_measurements", "prepared_observations",
                              "hourly_station_selections")}

    def test_import_preserves_source_values_flags_utc_gaps_and_selection(self):
        self.db.execute("INSERT INTO prepared_datasets (river_id, run_id) VALUES ('gail', 'saved')")
        self.db.execute("INSERT INTO prepared_measurements (river_id, series_id, station_id) "
                        "VALUES ('gail', 'saved-q', '1')")
        self.db.execute("INSERT INTO prepared_observations (river_id, series_id, observed_at, value) "
                        "VALUES ('gail', 'saved-q', '2000-01-01', 42)")
        prepared = {name: self.db.query(f"SELECT * FROM {name}") for name in
                    ("prepared_datasets", "prepared_measurements", "prepared_observations")}
        source = self.source / "gauges/discharge/hourly/ID_10.csv"
        before = source.read_bytes()
        run = import_lamah_b(self.db)
        rows = self.db.query("SELECT * FROM lamah_discharge_hourly WHERE gauge_id=10 "
                             "ORDER BY observed_at")
        self.assertEqual([row["qobs"] for row in rows], [1.25, None, 3.5])
        self.assertEqual([row["observed_at"].hour for row in rows], [0, 1, 3])
        self.assertEqual((rows[0]["ckhs"], rows[0]["qceq"], rows[0]["qcol"]), ("1", "0", "7"))
        weather = self.db.query("SELECT * FROM lamah_b_weather_hourly WHERE gauge_id=10 "
                               "ORDER BY observed_at")[0]
        self.assertEqual(weather["2m_temp"], -8.5)
        self.assertEqual(weather["total_et"], -0.1)
        self.assertEqual(weather["import_run_id"], run)
        self.assertEqual(self.db.selected_station_ids(), ["1"])
        self.assertEqual({name: self.db.query(f"SELECT * FROM {name}") for name in prepared}, prepared)
        self.assertEqual(source.read_bytes(), before)
        files = self.db.query("SELECT * FROM lamah_import_files WHERE run_id=?", [run])
        self.assertEqual(len(files), 4)
        self.assertEqual(len(files[0]["sha256"]), 64)
        self.assertIn("no exact LamaH ID; skipped", self.db.query(
            "SELECT log FROM lamah_import_runs WHERE id=?", [run])[0]["log"])
        self.assertFalse(list(Path(self.db.directory).glob("lamah-stage-*")))
        summaries = self.db.catchment_stations()
        stored = next(row for row in summaries if row["id"] == "1")
        discharge = next(row for row in stored["downloaded_measurements"]
                         if row["parameter"] == "lamah_discharge")
        self.assertEqual(stored["lamah_id"], 10)
        self.assertEqual(discharge["expected_values"], 4)
        self.assertEqual(discharge["missing_values"], 2)
        self.assertEqual(stored["last_success"], self.db.query(
            "SELECT finished_at FROM lamah_import_runs WHERE id=?", [run])[0]["finished_at"])

    def test_rerun_replaces_not_appends_and_shared_gauges_are_not_river_copies(self):
        import_lamah_b(self.db, "isel")
        untouched = self.db.query("SELECT * FROM lamah_discharge_hourly WHERE gauge_id=30")
        import_lamah_b(self.db)
        self.discharge(10, (5, 6), (0, 1))
        import_lamah_b(self.db)
        self.assertEqual(self.db.query("SELECT count(*) n FROM lamah_discharge_hourly "
                                      "WHERE gauge_id=10")[0]["n"], 2)
        self.assertEqual(self.db.query("SELECT * FROM lamah_discharge_hourly WHERE gauge_id=30"),
                         untouched)
        self.db.apply_selection([])
        self.assertEqual(self.db.query("SELECT count(*) n FROM lamah_gauges")[0]["n"], 3)

    def test_missing_file_or_invalid_last_gauge_keeps_entire_previous_import(self):
        import_lamah_b(self.db)
        before = self.data()
        self.discharge(10, (100, 200), (0, 1))
        path = self.discharge(20, (1, 2), (0, 0))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            import_lamah_b(self.db)
        self.assertEqual(self.data(), before)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            import_lamah_b(self.db)
        self.assertEqual(self.data(), before)
        self.assertEqual(self.db.query("SELECT status FROM lamah_import_runs "
                                      "ORDER BY started_at DESC LIMIT 1")[0]["status"], "failed")

    def test_malformed_calendar_numeric_and_headers_fail_without_partial_publication(self):
        cases = [
            ([*CALENDAR, "qobs", "ckhs", "qceq", "qcol"], [2000, 1, 1, 0, 1, 1, 1, 0, 0]),
            ([*CALENDAR, "qobs", "ckhs", "qceq", "qcol"], [2000, 1, 1, 0, 0, "nan", 1, 0, 0]),
            ([*CALENDAR, "qobs", "ckhs", "qceq", "qcol"], [2000, 1, 1, 0, 0, -2, 1, 0, 0]),
            (["bad"], [1]),
        ]
        for columns, row in cases:
            with self.subTest(row=row):
                self.write("gauges/discharge/hourly/ID_10.csv", columns, [row])
                with self.assertRaises(ValueError):
                    import_lamah_b(self.db)
                self.assertEqual(self.db.query("SELECT count(*) n FROM lamah_discharge_hourly")[0]["n"], 0)

    def test_weather_uses_utc_calendar_not_redundant_source_doy(self):
        self.write("incremental/weather/hourly/ID_10.csv",
                   [*CALENDAR, "DOY", "HOD", *WEATHER_COLUMNS],
                   [[2000, 3, 29, 23, 0, 90, 23, *([1] * 14), -999]])
        import_lamah_b(self.db)
        row = self.db.query("SELECT * FROM lamah_b_weather_hourly WHERE gauge_id=10")[0]
        self.assertEqual(str(row["observed_at"]), "2000-03-29 23:00:00")
        self.assertIsNone(row["volsw_4"])
        self.assertEqual(self.db.query("SELECT missing_count FROM lamah_import_files "
                                      "WHERE gauge_id=10 AND kind='weather'")[0]["missing_count"], 1)

    def test_ambiguous_matches_are_skipped_and_mapping_conflicts_are_rejected(self):
        self.write("gauges/attributes/Gauge_attributes.csv",
                   ["ID", "govnr", "country"],
                   [[10, 1, "AUT"], [11, 1, "AUT"], [20, 2, "AUT"], [30, 3, "DEU"]])
        run = import_lamah_b(self.db)
        self.assertEqual(self.db.query("SELECT gauge_id FROM lamah_gauges"), [{"gauge_id": 20}])
        self.assertIn("ambiguous LamaH ID", self.db.query(
            "SELECT log FROM lamah_import_runs WHERE id=?", [run])[0]["log"])
        before = self.data()
        self.write("gauges/attributes/Gauge_attributes.csv",
                   ["ID", "govnr", "country"], [[10, 2, "AUT"]])
        with self.assertRaisesRegex(ValueError, "conflicts"):
            import_lamah_b(self.db)
        self.assertEqual(self.data(), before)

    def test_no_matches_fail_and_linked_sources_are_not_read(self):
        self.write("gauges/attributes/Gauge_attributes.csv",
                   ["ID", "govnr", "country"], [[10, 1, "DEU"]])
        with self.assertRaisesRegex(ValueError, "No river water stations"):
            import_lamah_b(self.db)
        with patch.object(Path, "is_junction", return_value=True):
            with self.assertRaisesRegex(ValueError, "Linked catchment path"):
                import_lamah_b(self.db)

    def test_source_change_during_parse_fails_and_keeps_saved_data(self):
        import_lamah_b(self.db)
        before = self.data()
        with patch("flowmorrow.storage.lamah_measurements._digest", side_effect=["before", "after"]):
            with self.assertRaisesRegex(ValueError, "source changed"):
                import_lamah_b(self.db)
        self.assertEqual(self.data(), before)

    def test_publication_failure_rolls_back_replacement(self):
        import_lamah_b(self.db)
        before = self.data()
        self.discharge(10, (10,), (0,))
        original = self.db.transaction

        from contextlib import contextmanager

        @contextmanager
        def fail_commit():
            with original() as con:
                yield con
                raise RuntimeError("publication failed")

        with patch.object(self.db, "transaction", fail_commit):
            with self.assertRaisesRegex(RuntimeError, "publication failed"):
                import_lamah_b(self.db)
        self.assertEqual(self.data(), before)

    def test_restart_preserves_imports_and_loads_log_without_repeating_cleanup(self):
        import_lamah_b(self.db)
        before = self.data()
        self.db.close()
        self.db = Database(self.db.directory)
        self.assertEqual(self.data(), before)
        manager = LamaHImportManager(self.db)
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "success")
        self.db.execute("INSERT INTO lamah_import_runs (id, river_id, status, started_at) "
                        "VALUES ('interrupted', 'isel', 'running', '2020-01-01')")
        self.db.close()
        self.db = Database(self.db.directory)
        self.assertEqual(self.db.query("SELECT status FROM lamah_import_runs "
                                      "WHERE id='interrupted'")[0]["status"], "interrupted")
        self.assertEqual(self.data(), before)

    def test_card_callbacks_worker_guard_and_river_specific_logs(self):
        app = create_app(self.db)
        panel = find(app.layout, "lamah-import-log-panel")
        self.assertFalse(panel.open)
        self.assertIsNotNone(find(panel, "lamah-import-log"))
        manager = app.flowmorrow_lamah_import
        manager.guard.acquire()
        try:
            with self.assertRaisesRegex(ValueError, "already running"):
                manager.start("gail")
        finally:
            manager.guard.release()
        manager.start("gail", background=False)
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "success")
        refresh = callback(app, "lamah-import-log.children")
        log, disabled, poll_disabled, result, activity = refresh(0, None, "gail")
        self.assertIn("Import success", log)
        self.assertFalse(disabled)
        self.assertTrue(poll_disabled)
        self.assertEqual(activity, "false")
        self.assertEqual(result["river"], "gail")
        self.assertIn("No LamaH", refresh(0, None, "isel")[0])
        self.assertIsNone(refresh(0, None, "isel")[3])
        error = {"river": "gail", "error": "A LamaH import is already running"}
        self.assertIn("already running", refresh(0, error, "gail")[0])
        self.assertNotIn("already running", refresh(0, error, "isel")[0])
        with patch.object(manager, "start", return_value="token") as start:
            self.assertEqual(callback(app, "lamah-import-request.data")(1, "isel"),
                             {"river": "isel", "id": "token"})
            start.assert_called_once_with("isel")

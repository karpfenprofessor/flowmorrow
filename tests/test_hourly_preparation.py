"""Offline hourly snapshots, frequency isolation, migration and callback regressions."""

import csv
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb
from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.app.preparation import selected_inputs
from flowmorrow.hourly import HourlyImporter
from flowmorrow.preparation import PreparationManager
from flowmorrow.storage.database import Database
from test_app import find
from test_history import series, station
from test_weather import weather_station


class HourlyPreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.db.close())
        self.db.save_stations([station("1"), station("2")], "gail")
        self.db.save_stations([station("1")], "isel")
        self.db.save_stations([weather_station()], "gail", kinds=["weather"])
        self.q = "1:discharge:hourly"
        self.rain = "hourly-rain"
        self.db.execute("""
            INSERT INTO hourly_series (id, station_id, parameter, unit, time_basis)
            VALUES (?, '1', 'discharge', 'm³/s', 'UTC'),
                   (?, 'geosphere:1', 'precipitation', 'mm', 'UTC'),
                   ('unselected', '2', 'discharge', 'm³/s', 'UTC')
        """, [self.q, self.rain])
        for hour, value in [(0, 0), (1, None), (3, 5), (4, float("inf"))]:
            self.db.execute("""
                INSERT INTO hourly_observations
                    (series_id, observed_at, value, original_value, ckhs, qceq, qcol)
                VALUES (?, ?, ?, ?, '1', '2', '3')
            """, [self.q, datetime(2024, 3, 31, hour), value, "-999" if value is None else str(value)])
        for hour in (1, 2, 3):
            self.db.execute("""
                INSERT INTO hourly_observations
                    (series_id, observed_at, value, original_value, quality_flag)
                VALUES (?, ?, ?, ?, '20')
            """, [self.rain, datetime(2024, 3, 31, hour), hour, str(hour)])
        self.db.apply_hourly_selection(["1", "geosphere:1"], "gail")

    def callback(self, app, output):
        return next(v["callback"].__wrapped__ for k, v in app.callback_map.items() if output in k)

    def prepare(self, ids=None, river="gail"):
        return self.db.prepare_measurements(ids or [self.q, self.rain], river, frequency="hourly")

    def test_hourly_coverage_overlap_gaps_and_all_quality_fields(self):
        rows = {r["id"]: r for r in self.db.preparation_measurements(frequency="hourly")}
        self.assertEqual(set(rows), {self.q, self.rain})
        self.assertEqual((rows[self.q]["valid_count"], rows[self.q]["missing_count"]), (2, 2))
        before = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        saved = self.prepare()
        self.assertEqual((saved["first_day"], saved["last_day"]),
                         ("2024-03-31 01:00:00", "2024-03-31 03:00:00"))
        self.assertEqual((saved["step_count"], saved["row_count"], saved["missing_count"]), (3, 6, 2))
        self.assertEqual(saved["time_basis"], "UTC")
        q = self.db.query("""
            SELECT * FROM prepared_observations WHERE series_id=? ORDER BY observed_at
        """, [self.q])
        # UTC spring DST date still has a 02:00 hour.
        self.assertEqual([r["observed_at"].hour for r in q], [1, 2, 3])
        self.assertEqual([r["value"] for r in q], [None, None, 5])
        self.assertEqual((q[0]["source_value"], q[0]["original_value"], q[0]["ckhs"],
                          q[0]["qceq"], q[0]["qcol"]), (-999, "-999", "1", "2", "3"))
        self.assertIsNone(q[1]["ckhs"])
        self.assertEqual(self.db.query(
            "SELECT quality_flag FROM prepared_observations WHERE series_id=?", [self.rain]),
            [{"quality_flag": "20"}] * 3)
        self.assertEqual(before, self.db.query(
            "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"))

    def test_daily_hourly_and_rivers_publish_independently_and_survive_reopening(self):
        daily = series("1")
        self.db.save_series("1", [daily])
        self.db.apply_selection(["1"])
        self.db.execute("INSERT INTO observations (series_id, day, value) VALUES (?, '2024-01-01', 9)",
                        [daily["id"]])
        saved_daily = self.db.prepare_measurements([daily["id"]])
        self.db.apply_hourly_selection(["1"], "isel")
        saved_isel = self.prepare([self.q], "isel")
        self.prepare()
        saved_hourly = self.prepare([self.rain])
        self.assertEqual(self.db.prepared_summary(), saved_daily)
        self.assertEqual(self.db.prepared_summary("isel", "hourly"), saved_isel)
        self.db.execute("UPDATE hourly_observations SET value=999")
        self.db.apply_hourly_selection([])
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(self.db.prepared_summary("gail", "hourly"), saved_hourly)
        self.assertEqual([r["value"] for r in self.db.prepared_chart_series(
            [self.rain], "2024-03-31", "2024-03-31", frequency="hourly")], [1, 2, 3])
        self.assertEqual(self.db.prepared_chart_series(
            [self.rain], "2024-03-31", "2024-03-31"), [])
        self.assertEqual(self.db.prepared_chart_series(
            [self.rain], "2024-03-31", "2024-03-31", "isel", "hourly"), [])

    def test_incompatible_time_bases_no_overlap_and_stale_selection_preserve_snapshot(self):
        saved = self.prepare()
        self.db.execute("UPDATE hourly_series SET time_basis='unspecified wall-clock' WHERE id=?",
                        [self.q])
        with self.assertRaisesRegex(ValueError, "incompatible time bases"):
            self.prepare()
        self.db.execute("UPDATE hourly_series SET time_basis='UTC'")
        self.db.execute("UPDATE hourly_observations SET observed_at=observed_at + INTERVAL '1 year' "
                        "WHERE series_id=?", [self.rain])
        with self.assertRaisesRegex(ValueError, "no overlapping"):
            self.prepare()
        for ids in ([self.q, "unselected"], ["unavailable"]):
            with self.assertRaises(ValueError):
                self.prepare(ids)
        with self.assertRaises(ValueError):
            self.db.prepared_summary(frequency="monthly")
        self.assertEqual(self.db.prepared_summary("gail", "hourly"), saved)

    def test_hourly_failed_publication_rolls_back_and_can_retry(self):
        saved = self.prepare()
        before = self.db.query("SELECT * FROM prepared_observations ORDER BY series_id, observed_at")
        transaction = self.db.transaction

        class FailPublication:
            def __init__(self, con):
                self.con = con

            def execute(self, sql, params=None):
                if "INSERT INTO prepared_observations" in sql:
                    raise RuntimeError("Simulated disk failure")
                return self.con.execute(sql, params or [])

        @contextmanager
        def failing():
            with transaction() as con:
                yield FailPublication(con)

        with patch.object(self.db, "transaction", failing), self.assertRaises(RuntimeError):
            self.prepare([self.rain])
        self.assertEqual(self.db.prepared_summary("gail", "hourly"), saved)
        self.assertEqual(before, self.db.query(
            "SELECT * FROM prepared_observations ORDER BY series_id, observed_at"))
        self.prepare([self.rain])

    def test_worker_progress_and_saved_results_are_frequency_scoped(self):
        manager = PreparationManager(self.db)
        manager.start([self.q], frequency="hourly", background=False)
        self.assertEqual(manager.snapshot("gail", "hourly")["run"]["status"], "success")
        self.assertIsNone(manager.snapshot("gail")["run"])
        saved = manager.snapshot("gail", "hourly")["saved"]
        manager.start(["missing"], background=False)
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "failed")
        self.assertEqual(manager.snapshot("gail", "hourly")["saved"], saved)
        manager.guard.acquire()
        try:
            with self.assertRaisesRegex(ValueError, "already running"):
                manager.start([self.q], frequency="hourly")
        finally:
            manager.guard.release()

    def test_callbacks_follow_toggle_reject_stale_start_and_plot_hours(self):
        self.prepare()
        app = create_app(self.db)
        refresh = self.callback(app, "preparation-measurements.data")
        with patch("flowmorrow.app.preparation.ctx") as ctx:
            ctx.triggered_id = "model-frequency-toggle"
            rows, selected, _, context = refresh(
                [], "gail", "", "", 0, [], [], [], [], None, "hourly")
        self.assertEqual({r["series_id"] for r in rows}, {self.q, self.rain})
        self.assertIs(selected, no_update)
        self.assertEqual(context["frequency"], "hourly")
        ids = [r["id"] for r in rows]
        context["selected_ids"] = ids
        start = self.callback(app, "preparation-request.data")
        with patch.object(app.flowmorrow_preparation, "start", return_value="run") as worker:
            request, error = start(1, "gail", rows, ids, context, "hourly")
            self.assertEqual(request["frequency"], "hourly")
            self.assertEqual(error, "")
            worker.assert_called_once_with([r["series_id"] for r in rows], "gail", frequency="hourly")
        with self.assertRaises(ValueError):
            selected_inputs(rows, ids, context, "gail", "daily")
        self.assertIn("current river and frequency", start(1, "gail", rows, ids, context, "daily")[1])
        controls = self.callback(app, "preparation-chart-context.data")
        with patch("flowmorrow.app.preparation.ctx") as ctx:
            ctx.triggered_id = "model-frequency-toggle"
            chart = controls("gail", None, 0, "model", "preparation", 0,
                             {"river": "gail", "frequency": "daily"}, [], ["1"], "hourly")
        self.assertEqual(chart[4], [])
        self.assertEqual(chart[5:9], ("2024-03-31",) * 4)
        render = self.callback(app, "preparation-chart.figure")
        fig = render(chart[0], ["geosphere:1"], ["1"], chart[5], chart[6], "gail", 0, 0, "hourly")
        self.assertEqual(len(fig.data), 2)
        self.assertIn("%H:%M", fig.data[0].hovertemplate)
        self.assertIn("UTC", fig.layout.xaxis.title.text)
        self.assertEqual(fig.layout.xaxis.range[-1], "2024-04-01T00:00:00")
        stale = render(chart[0], [], ["1"], chart[5], chart[6], "gail", 0, 0, "daily")
        self.assertFalse(stale.data)
        self.assertTrue(all(not t.connectgaps for t in fig.data))

    def test_verified_lamah_import_and_existing_import_upgrade_do_not_shift_hours(self):
        directory = Path(self.temp.name) / "hourly" / "extracted"
        directory.mkdir(parents=True)
        source = directory / "1-discharge-hourly.csv"
        source.write_text("YYYY;MM;DD;hh;mm;qobs;ckhs;qceq;qcol\n2024;7;1;12;0;5;1;2;3\n")
        with (directory / "station-manifest.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["river", "ehyd_station_id", "status", "filename", "discharge_unit", "lamah_id"])
            writer.writerow(["gail", "1", "extracted", source.name, "m3/s", "565"])
        self.assertIn("imported 1", HourlyImporter(self.db).run("gail"))
        row = self.db.query("SELECT * FROM hourly_series WHERE id=?", [self.q])[0]
        self.assertEqual(row["time_basis"], "UTC")
        self.assertIn("LamaH-CE", row["metadata"])
        before = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        # Simulate the former import behavior, then reopen with its retained manifest.
        self.db.execute("UPDATE hourly_series SET time_basis='unspecified wall-clock', metadata=NULL "
                        "WHERE id=?", [self.q])
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(self.db.query("SELECT time_basis FROM hourly_series WHERE id=?",
                                       [self.q])[0]["time_basis"], "UTC")
        self.assertEqual(before, self.db.query(
            "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"))


class HourlyGapFillingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.db.close())
        self.selected = []
        self.stations = {}

    def add_weather(self, sid, values, parameter="air_temperature", unit="°C", select=True):
        station_id = f"geosphere:{sid}"
        series_id = f"{station_id}:{parameter}:{unit}"
        self.stations[station_id] = weather_station(sid)
        self.db.save_stations(list(self.stations.values()), "gail", kinds=["weather"])
        self.db.execute("""
            INSERT INTO hourly_series (id, station_id, parameter, unit, time_basis)
            VALUES (?, ?, ?, ?, 'UTC')
        """, [series_id, station_id, parameter, unit])
        for hour, value in values.items():
            self.db.execute("""
                INSERT INTO hourly_observations
                    (series_id, observed_at, value, original_value, quality_flag)
                VALUES (?, ?, ?, ?, '20')
            """, [series_id, datetime(2024, 1, 1) + timedelta(hours=hour),
                  value, "-999" if value is None else str(value)])
        if select:
            self.selected.append(station_id)
        self.db.apply_hourly_selection(self.selected)
        return series_id

    def prepare(self, ids):
        return self.db.prepare_measurements(ids, frequency="hourly")

    def rows(self, sid):
        return self.db.query("""
            SELECT * FROM prepared_observations WHERE series_id=? ORDER BY observed_at
        """, [sid])

    def test_donors_average_original_readings_and_preserve_sources_and_provenance(self):
        a = self.add_weather(1, {0: 0, 1: None, 3: 30, 4: 40})
        b = self.add_weather(2, {0: 2, 1: 6, 3: 8, 4: 10})
        c = self.add_weather(3, {0: 4, 1: 10, 2: float("inf"), 3: 12, 4: 14})
        # Available but unselected series and stations, other units/parameters
        # and stations belonging only to another river must not contribute.
        self.add_weather(4, {0: 999, 1: 999, 4: 999}, select=False)
        self.add_weather(1, {0: 999, 1: 999, 4: 999}, parameter="snow_depth", unit="cm")
        other_unit = self.add_weather(5, {0: 999, 1: 999, 4: 999}, unit="K")
        other_parameter = self.add_weather(
            6, {0: 999, 1: 999, 4: 999}, parameter="water_temperature")
        other_river = self.add_weather(7, {0: 999, 1: 999, 4: 999}, select=False)
        self.db.execute("UPDATE river_stations SET river_id='isel' WHERE station_id='geosphere:7'")
        self.db.apply_hourly_selection(["geosphere:7"], "isel")
        before = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        saved = self.prepare([a, b, c, other_unit, other_parameter])
        self.assertNotIn(other_river, [r["series_id"] for r in saved["measurements"]])
        rows = self.rows(a)
        self.assertEqual([r["value"] for r in rows], [0, 8, 20, 30, 40])
        self.assertEqual(rows[1]["fill_method"], "station_mean")
        self.assertEqual(rows[1]["donor_station_ids"], ["geosphere:2", "geosphere:3"])
        self.assertEqual((rows[1]["original_value"], rows[1]["source_value"],
                          rows[1]["quality_flag"]), ("-999", -999, "20"))
        self.assertIsNone(rows[0]["fill_method"])
        self.assertEqual(rows[2]["fill_method"], "linear_interpolation")
        self.assertIsNone(rows[2]["donor_station_ids"])
        self.assertEqual(self.rows(b)[2]["value"], 7)
        self.assertEqual(self.rows(c)[2]["value"], 11)
        self.assertEqual(before, self.db.query(
            "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"))
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(self.rows(a), rows)

    def test_precipitation_donors_first_then_zero_fallback_without_interpolation(self):
        a = self.add_weather(1, {0: 1, 1: None, 3: 2, 4: 3}, "precipitation", "mm")
        b = self.add_weather(2, {0: 1, 1: 0, 3: 6, 4: 3}, "precipitation", "mm")
        c = self.add_weather(3, {0: 1, 1: None, 3: None, 4: 3}, "precipitation", "mm")
        saved = self.prepare([a, b, c])
        self.assertEqual(saved["missing_count"], 0)
        rows = self.rows(a)
        self.assertEqual([r["value"] for r in rows], [1, 0, 0, 2, 3])
        self.assertEqual(rows[1]["fill_method"], "station_copy")
        self.assertEqual(rows[1]["donor_station_ids"], ["geosphere:2"])
        # The other station's simultaneous fill must not be used as a donor.
        self.assertEqual(self.rows(c)[1]["donor_station_ids"], ["geosphere:2"])
        self.assertEqual(self.rows(c)[3]["value"], 4)
        self.assertEqual(self.rows(c)[3]["fill_method"], "station_mean")
        self.assertEqual(rows[2]["fill_method"], "zero_fallback")
        self.assertIsNone(rows[2]["donor_station_ids"])

    def test_temperature_interpolation_limit_is_twelve_missing_hours(self):
        a = self.add_weather(1, {0: 0, 13: 13, 27: 27})
        saved = self.prepare([a])
        rows = self.rows(a)
        self.assertEqual(saved["missing_count"], 13)
        self.assertEqual([r["value"] for r in rows[:14]], list(range(14)))
        self.assertTrue(all(r["fill_method"] == "linear_interpolation" for r in rows[1:13]))
        self.assertTrue(all(r["value"] is None for r in rows[14:27]))

    def test_zero_fallback_covers_long_rain_gaps_preserving_raw_values_and_temperature_gaps(self):
        rain = self.add_weather(1, {0: 5, 1: None, 2: float("inf"), 30: 6},
                                "precipitation", "mm")
        temp = self.add_weather(2, {0: 0, 30: 30})
        before = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        events = []
        saved = self.db.prepare_measurements(
            [rain, temp], frequency="hourly", report=lambda *args: events.append(args))
        rows = self.rows(rain)
        self.assertEqual([r["value"] for r in rows], [5] + [0] * 29 + [6])
        self.assertTrue(all(r["fill_method"] == "zero_fallback" for r in rows[1:30]))
        self.assertTrue(all(r["donor_station_ids"] is None for r in rows))
        self.assertEqual((rows[1]["original_value"], rows[1]["source_value"],
                          rows[1]["quality_flag"]), ("-999", -999, "20"))
        self.assertEqual(rows[2]["original_value"], "inf")
        self.assertTrue(all(r["value"] is None for r in self.rows(temp)[1:30]))
        self.assertEqual(saved["missing_count"], 29)
        self.assertEqual(before, self.db.query(
            "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"))
        self.assertEqual([(e[0], e[1]) for e in events], [
            ("validate", "running"), ("validate", "completed"),
            ("trim", "running"), ("trim", "completed"),
            ("fill", "running"), ("fill", "completed"),
            ("save", "running"), ("save", "completed"),
        ])
        self.assertIn("29 precipitation zeros", events[5][2])
        self.assertIn("29 missing values", events[5][2])

    def test_progress_includes_gap_filling_step_and_reaches_four(self):
        rain = self.add_weather(1, {0: 5, 2: 6}, "precipitation", "mm")
        app = create_app(self.db)
        self.assertEqual(find(app.layout, "preparation-progress").max, 4)
        manager = app.flowmorrow_preparation
        manager.start([rain], frequency="hourly", background=False)
        run = manager.snapshot("gail", "hourly")["run"]
        self.assertEqual([s["id"] for s in run["steps"]], ["validate", "trim", "fill", "save"])
        self.assertTrue(all(s["status"] == "completed" for s in run["steps"]))
        render = next(v["callback"].__wrapped__ for k, v in app.callback_map.items()
                      if "preparation-progress.value" in k)
        result = render([], [], None, "gail", None, 0, "hourly")
        self.assertEqual(result[3], 4)

    def test_partial_donor_fill_does_not_make_long_gap_short_or_supply_endpoints(self):
        a = self.add_weather(1, {0: 0, 14: 14})
        b = self.add_weather(2, {0: 0, **{h: 100 for h in range(2, 15)}})
        self.prepare([a, b])
        rows = self.rows(a)
        self.assertIsNone(rows[1]["value"])
        self.assertTrue(all(r["value"] == 100 for r in rows[2:14]))
        self.assertEqual(self.rows(b)[1]["value"], 50)

    def test_all_stations_constrain_range_even_when_donors_have_longer_history(self):
        donor = self.add_weather(1, {h: h for h in range(31)})
        kornat = self.add_weather(19, {24: 99, 28: 99})
        saved = self.prepare([donor, kornat])
        self.assertEqual((saved["first_day"], saved["last_day"]),
                         ("2024-01-02 00:00:00", "2024-01-02 04:00:00"))
        rows = self.rows(kornat)
        self.assertEqual([r["value"] for r in rows], [99, 25, 26, 27, 99])
        self.assertTrue(all(r["fill_method"] == "station_copy" for r in rows[1:4]))
        self.assertEqual(rows[0]["value"], 99)
        self.assertEqual(saved["missing_count"], 0)
        self.assertEqual(self.prepare([kornat])["first_day"], "2024-01-02 00:00:00")

    def test_unbounded_temperature_gap_without_donor_stays_missing(self):
        # Valid endpoints outside the hourly grid do not bracket aligned gaps.
        a = self.add_weather(1, {0: 0, 3: 3})
        self.db.execute("""
            UPDATE hourly_observations SET observed_at=observed_at + INTERVAL '30 minutes'
            WHERE series_id=? AND observed_at='2024-01-01 03:00:00'
        """, [a])
        self.prepare([a])
        self.assertEqual([r["value"] for r in self.rows(a)], [0, None, None, None])

    def test_failure_after_filling_rolls_back_snapshot_and_allows_retry(self):
        a = self.add_weather(1, {0: 0, 2: 2})
        b = self.add_weather(2, {0: 0, 1: 9, 2: 2})
        saved = self.prepare([a])
        before = self.rows(a)

        def fail(step, status, message):
            if step == "save" and status == "running":
                raise RuntimeError("Failure after gap filling")

        with self.assertRaisesRegex(RuntimeError, "after gap filling"):
            self.db.prepare_measurements([a, b], frequency="hourly", report=fail)
        self.assertEqual(self.rows(a), before)
        self.assertEqual(self.db.prepared_summary(frequency="hourly"), saved)
        self.prepare([a, b])
        self.assertEqual(self.rows(a)[1]["value"], 9)

    def test_existing_frequency_schema_adds_provenance_without_changing_snapshot(self):
        a = self.add_weather(1, {0: 0, 2: 2})
        saved = self.prepare([a])
        self.db.execute("ALTER TABLE prepared_observations DROP COLUMN fill_method")
        self.db.execute("ALTER TABLE prepared_observations DROP COLUMN donor_station_ids")
        before = self.db.query("""
            SELECT series_id, observed_at, value, original_value
            FROM prepared_observations ORDER BY series_id, observed_at
        """)
        self.db.close()
        for _ in range(2):
            self.db = Database(self.temp.name)
            self.assertEqual(self.db.prepared_summary(frequency="hourly"), saved)
            self.assertEqual(before, self.db.query("""
                SELECT series_id, observed_at, value, original_value
                FROM prepared_observations ORDER BY series_id, observed_at
            """))
            self.assertTrue(all(r["fill_method"] is None for r in self.rows(a)))
            self.db.close()


class PreparationMigrationTests(unittest.TestCase):
    def test_legacy_daily_snapshots_migrate_without_loss_and_migration_is_repeatable(self):
        with TemporaryDirectory() as directory:
            con = duckdb.connect(str(Path(directory) / "flowmorrow.duckdb"))
            con.execute("""
                CREATE TABLE prepared_datasets (
                    river_id VARCHAR PRIMARY KEY, run_id VARCHAR, created_at VARCHAR,
                    first_day DATE, last_day DATE, measurement_count INTEGER,
                    day_count INTEGER, row_count BIGINT, missing_count BIGINT
                );
                CREATE TABLE prepared_measurements (
                    river_id VARCHAR, series_id VARCHAR, station_id VARCHAR, station_name VARCHAR,
                    parameter VARCHAR, unit VARCHAR, frequency VARCHAR, kind VARCHAR,
                    source_first_day DATE, source_last_day DATE,
                    valid_count BIGINT, missing_count BIGINT, PRIMARY KEY (river_id, series_id)
                );
                CREATE TABLE prepared_observations (
                    river_id VARCHAR, series_id VARCHAR, day DATE, value DOUBLE,
                    quality_flag VARCHAR, source_value DOUBLE, PRIMARY KEY (river_id, series_id, day)
                );
                INSERT INTO prepared_datasets VALUES
                    ('gail', 'old-run', '2024-01-01', '2024-02-28', '2024-03-01', 1, 3, 3, 1);
                INSERT INTO prepared_measurements VALUES
                    ('gail', 'q', '1', 'Gauge', 'discharge', 'm³/s', 'daily', 'water',
                     '2024-02-28', '2024-03-01', 2, 1);
                INSERT INTO prepared_observations VALUES
                    ('gail', 'q', '2024-02-28', 0, '20', 0),
                    ('gail', 'q', '2024-02-29', NULL, NULL, NULL),
                    ('gail', 'q', '2024-03-01', 5, '20', 5);
            """)
            con.close()
            for _ in range(2):
                db = Database(directory)
                try:
                    saved = db.prepared_summary()
                    self.assertEqual(saved["run_id"], "old-run")
                    self.assertEqual((saved["step_count"], saved["missing_count"]), (3, 1))
                    self.assertEqual(saved["time_basis"], "calendar date")
                    self.assertIsNone(db.prepared_summary(frequency="hourly"))
                    self.assertEqual([r["value"] for r in db.prepared_chart_series(
                        ["q"], "2024-02-28", "2024-03-01")], [0, None, 5])
                    self.assertEqual(db.query(
                        "SELECT source_value, quality_flag FROM prepared_observations "
                        "WHERE value=5"), [{"source_value": 5, "quality_flag": "20"}])
                finally:
                    db.close()

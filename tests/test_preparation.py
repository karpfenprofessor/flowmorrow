"""Hourly preparation helpers, chart controls, selection and worker regressions."""

from datetime import datetime
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from dash import no_update

from helpers import model_component_app as create_app
from flowmorrow.app.preparation import (
    filter_measurements, retained_selection, selected_inputs, selection_preview, table_rows,
)
from flowmorrow.app.views import prepared_chart
from flowmorrow.preparation import PreparationManager, common_range
from flowmorrow.storage.database import Database
from helpers import callback, seed_series, series, station, weather_station


class PreparationUnitTests(unittest.TestCase):
    def test_common_range_uses_inclusive_hourly_overlap_not_complete_intersection(self):
        rows = [
            {"id": "q", "first_day": "2024-01-01 01:00:00", "last_day": "2024-01-01 04:00:00"},
            {"id": "level", "first_day": "2024-01-01 02:00:00", "last_day": "2024-01-01 04:00:00"},
        ]
        self.assertEqual(common_range(rows, ["q", "level"]),
                         (datetime(2024, 1, 1, 2), datetime(2024, 1, 1, 4)))

    def test_prepared_chart_preserves_gaps_and_multiple_axes(self):
        rows = [
            {"series_id": "q", "station_name": "Gauge", "parameter": "discharge",
             "unit": "m³/s", "day": datetime(2024, 1, 1, hour), "value": value}
            for hour, value in [(2, None), (3, None), (4, 5)]
        ]
        rows.append({"series_id": "level", "station_name": "Gauge", "parameter": "water_level",
                     "unit": "cm", "day": datetime(2024, 1, 1, 2), "value": 20})
        figure = prepared_chart(rows, ["q", "level"], ["level"], "2024-01-01", "2024-01-01")
        self.assertEqual([trace.yaxis for trace in figure.data], ["y", "y", "y2"])
        self.assertEqual(list(figure.data[0].y), [None, None, 5])
        self.assertTrue(all(trace.connectgaps is False for trace in figure.data))
        self.assertEqual(figure.layout.yaxis.title.text, "m³/s / cm")
        self.assertEqual(figure.layout.yaxis2.overlaying, "y")
        self.assertIn("%H:%M", figure.data[0].hovertemplate)

    def test_filter_changes_keep_hidden_checked_inputs(self):
        rows = [
            {"id": "gail:hourly:q", "series_id": "q", "kind": "water", "parameter": "discharge"},
            {"id": "gail:hourly:rain", "series_id": "rain", "kind": "weather",
             "parameter": "precipitation"},
        ]
        ids = [row["id"] for row in rows]
        context = {"river": "gail", "rows": rows, "selected_ids": ids}
        self.assertEqual(filter_measurements(rows, [], []), rows)
        self.assertEqual(filter_measurements(rows, ["discharge"], ["precipitation"]), rows)
        visible = filter_measurements(rows, [], ["precipitation"])
        self.assertEqual(retained_selection(rows, visible, [], context, "gail", True), ids[:1])
        self.assertEqual(retained_selection(rows, visible, [], context, "isel", False), [])
        self.assertEqual(selected_inputs(rows, ids, context, "gail"), ["q", "rain"])

    def test_table_rows_have_hourly_ids_and_no_frequency(self):
        measurement = dict(id="q", parameter="discharge", first_day="2024-01-01 00:00:00",
                           last_day="2024-01-01 02:00:00", valid_count=2, missing_count=1,
                           unit="m³/s", missing_percentage=100 / 3)
        row = table_rows([measurement], "gail")[0]
        self.assertEqual(row["id"], "gail:hourly:q")
        self.assertEqual(row["measurement"], "Discharge")
        self.assertEqual(row["missing_percentage"], 33.33)
        self.assertNotIn("frequency", row)


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.db.close())
        self.db.save_stations([station("1"), station("2")])
        self.db.save_stations([station("1")], "isel")
        self.q = series()
        seed_series(self.db, "1", [
            self.q, {**self.q, "id": "level", "parameter": "water_level", "unit": "cm"},
            {**self.q, "id": "empty", "parameter": "water_temperature", "unit": "°C"},
        ])
        self.db.apply_selection(["1"])
        for hour, value in [(1, 0), (2, None), (4, 5)]:
            self.insert(self.q["id"], hour, value)
        for hour in (2, 3, 4):
            self.insert("level", hour, hour * 10)

    def insert(self, sid, hour, value):
        self.db.execute("""
            INSERT INTO hourly_observations
                (series_id, observed_at, value, quality_flag, original_value)
            VALUES (?, ?, ?, '20', ?)
        """, [sid, datetime(2024, 1, 1, hour), value, str(value) if value is not None else None])

    def add_weather(self):
        self.db.save_stations([weather_station()], kinds=["weather"])
        seed_series(self.db, "geosphere:1", [{
            **self.q, "id": "rain", "parameter": "precipitation", "unit": "mm",
        }])
        self.db.apply_selection(["1", "geosphere:1"])
        for hour in (1, 2, 4):
            self.insert("rain", hour, hour)

    def controls(self, app, river="gail", previous=None, left=None, right=None, trigger="preparation-poll"):
        with patch("flowmorrow.app.preparation.ctx") as context:
            context.triggered_id = trigger
            return callback(app, "preparation-chart-context.data")(
                river, None, 0, "model", "preparation", 0, previous, left or [], right or [])

    def test_chart_controls_refresh_on_success_retain_choices_and_reset_rivers(self):
        self.add_weather()
        app = create_app(self.db)
        empty = self.controls(app)
        self.assertEqual(empty[1:5], ([], [], [], []))
        self.assertIn("No prepared dataset", empty[-1])
        self.assertEqual(self.controls(app, previous=empty[0]), (no_update,) * 10)
        manager = app.flowmorrow_preparation
        manager.start([self.q["id"], "level", "rain"], background=False)
        saved = self.controls(app, previous=empty[0])
        self.assertEqual([o["value"] for o in saved[1]], ["geosphere:1"])
        self.assertEqual([o["value"] for o in saved[2]], ["1"])
        self.assertIn("cm", saved[2][0]["label"])
        self.assertEqual(saved[5:9], ("2024-01-01",) * 4)
        manager.start(["empty"], background=False)
        self.assertEqual(self.controls(app, previous=saved[0], left=["geosphere:1"], right=["1"]),
                         (no_update,) * 10)
        manager.start(["level"], background=False)
        replaced = self.controls(app, previous=saved[0], left=["geosphere:1", "1"], right=["1"])
        self.assertEqual(replaced[3:5], ([], ["1"]))
        switched = self.controls(app, "isel", replaced[0], [], ["1"])
        self.assertEqual(switched[3:7], ([], [], None, None))

    def test_chart_date_reset_restores_full_range_and_changes_revision(self):
        self.db.prepare_measurements(["level"])
        app = create_app(self.db)
        saved = self.controls(app)
        reset = self.controls(app, previous=saved[0], right=["1"],
                              trigger="preparation-chart-reset-dates")
        self.assertEqual(reset, (no_update,) * 5 + ("2024-01-01", "2024-01-01") + (no_update,) * 3)
        render = callback(app, "preparation-chart.figure")
        args = (saved[0], [], ["1"], "2024-01-01", "2024-01-01", "gail", 0)
        self.assertNotEqual(render(*args, 0).layout.uirevision, render(*args, 1).layout.uirevision)
        self.assertEqual(render(*args, 1).layout.xaxis.range[-1], "2024-01-02T00:00:00")
        empty = self.controls(app, "isel")
        reset = self.controls(app, "isel", empty[0], trigger="preparation-chart-reset-dates")
        self.assertEqual(reset, (no_update,) * 5 + (None, None) + (no_update,) * 3)

    def test_chart_reloads_persisted_dataset_and_uses_cache_while_worker_owns_database(self):
        self.add_weather()
        app = create_app(self.db)
        self.assertIsNone(app.flowmorrow_preparation.snapshot("gail")["saved"])
        self.db.prepare_measurements([self.q["id"], "rain"])
        saved = self.controls(app)
        for tab in ("main-tabs", "model-tabs"):
            restored = self.controls(app, previous=saved[0], left=["geosphere:1"], right=["1"], trigger=tab)
            self.assertEqual(restored[1:3], saved[1:3])
            self.assertEqual(restored[3:5], (["geosphere:1"], ["1"]))
        render = callback(app, "preparation-start.disabled")
        app.flowmorrow_preparation.guard.acquire()
        try:
            with patch.object(self.db, "prepared_summary", side_effect=AssertionError("Worker owns DB")):
                self.assertEqual(self.controls(app, previous=saved[0]), (no_update,) * 10)
                self.assertNotIn("No dataset", str(render([], [], None, "gail", None, 0)[5]))
        finally:
            app.flowmorrow_preparation.guard.release()

    def test_chart_handles_stale_scope_busy_empty_and_invalid_ranges(self):
        self.add_weather()
        self.db.prepare_measurements([self.q["id"], "level", "rain"])
        app = create_app(self.db)
        context = self.controls(app)[0]
        render = callback(app, "preparation-chart.figure")
        args = (context, ["geosphere:1", "1"], ["1", "geosphere:1"], "2024-01-01", "2024-01-01")
        figure = render(*args, "gail", 0)
        self.assertEqual([trace.yaxis for trace in figure.data], ["y", "y2", "y2"])
        with patch.object(self.db, "prepared_chart_series", side_effect=AssertionError("Unexpected read")):
            self.assertFalse(render(*args, "isel", 0).data)
            invalid = render(context, [], [], "2024-02-01", "2024-01-01", "gail", 0)
            self.assertIn("valid inclusive", invalid.layout.annotations[0].text)
            app.flowmorrow_preparation.guard.acquire()
            try:
                self.assertIn("running", render(*args, "gail", 1).layout.annotations[0].text)
            finally:
                app.flowmorrow_preparation.guard.release()
        self.assertFalse(render(context, ["unknown"], [], "2024-01-01", "2024-01-01", "gail", 3).data)

    def test_worker_progress_does_not_wait_for_database_lock_and_captures_river(self):
        manager = PreparationManager(self.db)
        entered, release = Event(), Event()
        original = self.db.prepare_measurements
        def gated_prepare(ids, river, run_id, report):
            def observe(step, status, message):
                report(step, status, message)
                if step == "trim" and status == "running":
                    entered.set()
                    if not release.wait(10):
                        raise RuntimeError("Test gate timed out")
            return original(ids, river, run_id, observe)
        with patch.object(self.db, "prepare_measurements", gated_prepare):
            try:
                manager.start([self.q["id"], "level"])
                self.assertTrue(entered.wait(5))
                snapshot = manager.snapshot("gail")
                self.assertEqual([s["status"] for s in snapshot["run"]["steps"]],
                                 ["completed", "running", "pending", "pending"])
                self.assertTrue(snapshot["busy"])
                self.assertIsNone(manager.snapshot("isel")["run"])
                with self.assertRaisesRegex(ValueError, "already running"):
                    manager.start(["level"], "isel")
            finally:
                release.set()
                self.assertTrue(manager.guard.acquire(timeout=10))
                manager.guard.release()
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "success")
        self.assertEqual(manager.snapshot("gail")["saved"]["row_count"], 6)

    def test_callbacks_keep_selection_on_refresh_and_clear_it_across_rivers(self):
        app = create_app(self.db)
        def refresh(river, rows, selected, context, trigger="stations-data"):
            with patch("flowmorrow.app.preparation.ctx") as current:
                current.triggered_id = trigger
                return callback(app, "preparation-measurements.data")(
                    [], river, "", "", 0, [], [], selected, rows, context)
        rows, selected, indices, context = refresh("gail", [], None, None)
        self.assertEqual((selected, indices), ([], []))
        chosen = [f"gail:hourly:{self.q['id']}", "gail:hourly:level"]
        context = refresh("gail", rows, chosen, context, "preparation-measurements")[3]
        self.assertEqual(refresh("gail", rows, chosen, context)[0:2], (no_update,) * 2)
        self.assertEqual(selection_preview(rows, chosen, context, "gail")[0], [self.q["id"], "level"])
        self.assertEqual(refresh("isel", rows, chosen, context)[1], [])
        render = callback(app, "preparation-start.disabled")
        self.assertFalse(render(chosen, rows, context, "gail", None, 0)[0])
        self.assertTrue(render(chosen, rows, context, "isel", None, 0)[0])

    def test_start_uses_all_checked_inputs_even_when_hidden(self):
        app = create_app(self.db)
        rows = table_rows(self.db.preparation_measurements(), "gail")
        ids = [f"gail:hourly:{self.q['id']}", "gail:hourly:level"]
        context = {"river": "gail", "rows": rows, "selected_ids": ids}
        with patch.object(app.flowmorrow_preparation, "start", return_value="run-id") as start:
            request, error = callback(app, "preparation-request.data")(
                1, "gail", filter_measurements(rows, ["water_level"], []), ["gail:hourly:level"], context)
        start.assert_called_once_with([self.q["id"], "level"], "gail")
        self.assertEqual(request["run_id"], "run-id")
        self.assertEqual(error, "")

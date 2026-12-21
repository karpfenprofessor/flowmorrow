"""Offline preparation validation, atomic storage, worker and UI callback tests."""

from contextlib import contextmanager
from datetime import date
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.app.preparation import (
    filter_measurements, retained_selection, selected_inputs, selection_preview, table_rows,
)
from flowmorrow.preparation import PreparationManager, common_range
from flowmorrow.storage.database import Database
from test_history import series, station


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), station("2")], "gail")
        self.db.save_stations([station("1")], "isel")
        self.daily = series("1")
        self.level = {**self.daily, "id": "level", "parameter": "water_level", "unit": "cm"}
        self.empty = {**self.daily, "id": "empty", "parameter": "water_temperature", "unit": "°C"}
        self.monthly = {**self.daily, "id": "monthly", "frequency": "monthly"}
        self.db.save_series("1", [self.daily, self.level, self.empty, self.monthly])
        self.db.save_series("2", [series("2")])
        self.db.apply_selection(["1"], "gail")
        for day, value in [(1, 0), (2, None), (4, 5), (5, float("nan")), (6, float("inf"))]:
            self.insert(self.daily["id"], f"2024-01-{day:02}", value)
        for day in (2, 3, 4):
            self.insert("level", f"2024-01-{day:02}", day * 10)

    def insert(self, sid, day, value):
        self.db.execute("""
            INSERT INTO observations (series_id, day, value, quality_flag, source_value)
            VALUES (?, ?, ?, '20', ?)
        """, [sid, day, value, value])

    def callback(self, app, output):
        return next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                    if output in key)

    def test_metrics_use_finite_values_and_exclude_monthly_and_unchecked_stations(self):
        rows = {row["id"]: row for row in self.db.daily_measurements()}
        self.assertEqual(set(rows), {self.daily["id"], "level", "empty"})
        daily = rows[self.daily["id"]]
        self.assertEqual((daily["first_day"], daily["last_day"]), ("2024-01-01", "2024-01-04"))
        self.assertEqual((daily["valid_count"], daily["missing_count"]), (2, 2))
        self.assertEqual(daily["missing_percentage"], 50)
        self.assertIsNone(rows["empty"]["first_day"])
        self.assertIsNone(rows["empty"]["missing_count"])
        self.assertEqual(self.db.daily_measurements("isel"), [])

    def test_common_range_is_inclusive_overlap_not_complete_day_intersection(self):
        rows = self.db.daily_measurements()
        self.assertEqual(common_range(rows, [self.daily["id"], "level"]),
                         (date(2024, 1, 2), date(2024, 1, 4)))
        self.assertEqual(common_range(rows, [self.daily["id"]]),
                         (date(2024, 1, 1), date(2024, 1, 4)))

    def test_invalid_empty_unavailable_monthly_and_wrong_river_inputs_are_rejected(self):
        for ids, river in [([], "gail"), (["empty"], "gail"), (["monthly"], "gail"),
                           (["unknown"], "gail"), ([series("2")["id"]], "gail"),
                           ([self.daily["id"]], "isel")]:
            with self.subTest(ids=ids, river=river), self.assertRaises(ValueError):
                self.db.prepare_measurements(ids, river)
        self.assertIsNone(self.db.prepared_summary())
        self.assertEqual(self.db.query("SELECT count(*) AS n FROM prepared_observations")[0]["n"], 0)

    def test_non_overlapping_series_fail_without_saved_changes(self):
        self.db.execute("DELETE FROM observations WHERE series_id='level'")
        self.insert("level", "2025-01-01", 1)
        with self.assertRaisesRegex(ValueError, "no overlapping"):
            self.db.prepare_measurements([self.daily["id"], "level"])
        self.assertIsNone(self.db.prepared_summary())

    def test_aligns_calendar_keeps_gaps_and_quality_metadata_without_touching_sources(self):
        before = self.db.query("SELECT * FROM observations WHERE series_id='level' ORDER BY day")
        events = []
        summary = self.db.prepare_measurements(
            [self.daily["id"], "level"], report=lambda *args: events.append(args))
        self.assertEqual((summary["first_day"], summary["last_day"]), ("2024-01-02", "2024-01-04"))
        self.assertEqual((summary["measurement_count"], summary["day_count"], summary["row_count"],
                          summary["missing_count"]), (2, 3, 6, 2))
        rows = self.db.query("""
            SELECT * FROM prepared_observations WHERE series_id=? ORDER BY day
        """, [self.daily["id"]])
        self.assertEqual([row["day"] for row in rows],
                         [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)])
        self.assertEqual([row["value"] for row in rows], [None, None, 5])
        self.assertEqual(rows[0]["quality_flag"], "20")
        self.assertIsNone(rows[1]["quality_flag"])
        self.assertEqual(rows[2]["source_value"], 5)
        self.assertEqual(before, self.db.query(
            "SELECT * FROM observations WHERE series_id='level' ORDER BY day"))
        self.assertEqual([(event[0], event[1]) for event in events], [
            ("validate", "running"), ("validate", "completed"),
            ("trim", "running"), ("trim", "completed"), ("save", "running"), ("save", "completed"),
        ])

    def test_single_shared_day_and_leap_day_are_retained(self):
        self.db.execute("DELETE FROM observations")
        self.insert(self.daily["id"], "2024-02-28", 0)
        self.insert(self.daily["id"], "2024-03-01", 1)
        summary = self.db.prepare_measurements([self.daily["id"]])
        self.assertEqual((summary["day_count"], summary["missing_count"]), (3, 1))
        self.insert("level", "2024-03-01", 5)
        summary = self.db.prepare_measurements([self.daily["id"], "level"])
        self.assertEqual((summary["day_count"], summary["row_count"]), (1, 2))

    def test_rerun_replaces_only_current_river_and_does_not_duplicate_rows(self):
        self.db.apply_selection(["1"], "isel")
        isel = self.db.prepare_measurements([self.daily["id"]], "isel")
        self.db.prepare_measurements([self.daily["id"], "level"], "gail")
        self.db.prepare_measurements(["level"], "gail")
        self.assertEqual(self.db.prepared_summary()["measurement_count"], 1)
        self.assertEqual(self.db.prepared_summary()["row_count"], 3)
        self.assertEqual(self.db.prepared_summary("isel"), isel)
        self.assertEqual(self.db.query(
            "SELECT DISTINCT series_id FROM prepared_observations WHERE river_id='gail'"),
            [{"series_id": "level"}])

    def test_failed_publication_rolls_back_deletions_and_inserts(self):
        previous = self.db.prepare_measurements([self.daily["id"]])
        old_rows = self.db.query("SELECT * FROM prepared_observations ORDER BY day")
        transaction = self.db.transaction

        class FailPublication:
            def __init__(self, connection):
                self.connection = connection

            def execute(self, sql, params=None):
                if "INSERT INTO prepared_observations" in sql:
                    raise RuntimeError("Simulated disk failure")
                return self.connection.execute(sql, params or [])

        @contextmanager
        def failing_transaction():
            with transaction() as connection:
                yield FailPublication(connection)

        with patch.object(self.db, "transaction", failing_transaction):
            with self.assertRaisesRegex(RuntimeError, "Simulated disk"):
                self.db.prepare_measurements(["level"])
        self.assertEqual(self.db.prepared_summary(), previous)
        self.assertEqual(self.db.query("SELECT * FROM prepared_observations ORDER BY day"), old_rows)
        # A failed run leaves neither a staging table nor an unusable transaction.
        self.db.prepare_measurements(["level"])

    def test_snapshot_survives_source_revisions_and_reopening(self):
        saved = self.db.prepare_measurements(["level"])
        self.db.execute("UPDATE observations SET value=999 WHERE series_id='level'")
        self.assertEqual(self.db.query(
            "SELECT min(value) AS n FROM prepared_observations")[0]["n"], 20)
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(PreparationManager(self.db).snapshot("gail")["saved"], saved)

    def test_worker_progress_is_readable_while_database_is_locked_and_duplicate_start_rejected(self):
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
                manager.start([self.daily["id"], "level"])
                self.assertTrue(entered.wait(5))
                snapshot = manager.snapshot("gail")
                self.assertEqual([s["status"] for s in snapshot["run"]["steps"]],
                                 ["completed", "running", "pending"])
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

    def test_worker_failure_exposes_failed_step_and_preserves_saved_dataset(self):
        saved = self.db.prepare_measurements(["level"])
        manager = PreparationManager(self.db)
        manager.start(["empty"], background=False)
        snapshot = manager.snapshot("gail")
        self.assertEqual(snapshot["run"]["status"], "failed")
        self.assertEqual(snapshot["run"]["steps"][0]["status"], "failed")
        self.assertEqual(snapshot["saved"], saved)
        self.assertFalse(snapshot["busy"])
        manager.start(["level"], background=False)
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "success")

    def test_callbacks_start_unchecked_keep_selection_on_refresh_and_reset_across_rivers(self):
        app = create_app(self.db)
        callback = self.callback(app, "preparation-measurements.data")

        def refresh(river, rows, selected, context, trigger="stations-data", water=None, weather=None):
            with patch("flowmorrow.app.preparation.ctx") as callback_context:
                callback_context.triggered_id = trigger
                return callback([], river, "", "", 0, water or [], weather or [], selected, rows, context)

        rows, selected, indices, context = refresh("gail", [], None, None)
        self.assertEqual((selected, indices), ([], []))
        chosen = [f"gail:{self.daily['id']}", "gail:level"]
        context = refresh("gail", rows, chosen, context, "preparation-measurements")[3]
        self.assertEqual(refresh("gail", rows, chosen, context)[0:2], (no_update,) * 2)
        self.assertEqual(selected_inputs(rows, chosen, context, "gail"),
                         [self.daily["id"], "level"])
        self.assertEqual(selection_preview(rows, chosen, context, "gail")[0],
                         [self.daily["id"], "level"])
        self.assertEqual(refresh("isel", rows, chosen, context)[1], [])
        with self.assertRaises(ValueError):
            selected_inputs(rows, chosen, context, "isel")
        render = self.callback(app, "preparation-start.disabled")
        self.assertTrue(render([], rows, {**context, "selected_ids": []}, "gail", None, 0)[0])
        self.assertFalse(render(chosen, rows, context, "gail", None, 0)[0])
        self.assertTrue(render(chosen, rows, context, "isel", None, 0)[0])
        self.assertTrue(render(["gail:empty"], rows, {**context, "selected_ids": ["gail:empty"]},
                               "gail", None, 0)[0])
        self.assertEqual(self.db.enabled_ids(), ["1"])

    def test_category_filters_union_station_kinds_and_empty_means_all(self):
        rows = [
            {"id": "water-q", "kind": "water", "parameter": "discharge"},
            {"id": "water-level", "kind": "water", "parameter": "water_level"},
            {"id": "weather-rain", "kind": "weather", "parameter": "precipitation"},
            {"id": "weather-temp", "kind": "weather", "parameter": "air_temperature"},
        ]
        self.assertEqual(filter_measurements(rows, [], []), rows)
        self.assertEqual(filter_measurements(rows, ["discharge"], []), rows[:1])
        self.assertEqual(filter_measurements(rows, [], ["precipitation"]), rows[2:3])
        self.assertEqual(filter_measurements(rows, ["discharge"], ["precipitation"]),
                         [rows[0], rows[2]])
        self.assertEqual(filter_measurements(rows, ["discharge", "water_level"], []), rows[:2])
        self.assertEqual(filter_measurements(rows, ["precipitation"], []), [])

    def test_filter_changes_keep_hidden_selections_and_visible_uncheck_does_not_remove_hidden(self):
        rows = table_rows(self.db.daily_measurements(), "gail")
        ids = [f"gail:{self.daily['id']}", "gail:level"]
        context = {"river": "gail", "rows": rows, "selected_ids": ids}
        visible = filter_measurements(rows, ["water_level"], [])
        self.assertEqual(retained_selection(rows, rows, ids, context, "gail", False), ids)
        self.assertEqual(retained_selection(rows, visible, [], context, "gail", True), ids[:1])
        self.assertEqual(retained_selection(rows, visible, [], context, "isel", False), [])
        self.assertEqual(selected_inputs(context["rows"], context["selected_ids"], context, "gail"),
                         [self.daily["id"], "level"])

    def test_start_uses_all_checked_inputs_even_when_some_are_hidden(self):
        app = create_app(self.db)
        rows = table_rows(self.db.daily_measurements(), "gail")
        ids = [f"gail:{self.daily['id']}", "gail:level"]
        context = {"river": "gail", "rows": rows, "selected_ids": ids}
        callback = self.callback(app, "preparation-request.data")
        with patch.object(app.flowmorrow_preparation, "start", return_value="run-id") as start:
            request, error = callback(1, "gail", filter_measurements(rows, ["water_level"], []),
                                      ["gail:level"], context)
        start.assert_called_once_with([self.daily["id"], "level"], "gail")
        self.assertEqual(request["run_id"], "run-id")
        self.assertEqual(error, "")

    def test_filter_table_exposes_dates_counts_and_unit_without_a_graph(self):
        rows = table_rows(self.db.daily_measurements(), "gail")
        row = next(row for row in rows if row["series_id"] == self.daily["id"])
        self.assertEqual(row["measurement"], "Daily mean discharge")
        self.assertEqual((row["first_day"], row["last_day"]), ("2024-01-01", "2024-01-04"))
        self.assertEqual((row["unit"], row["missing_percentage"]), ("m³/s", 50))


if __name__ == "__main__":
    unittest.main()

"""LamaH input discovery, trimming, provenance, atomic saves and Dash callbacks."""

from contextlib import contextmanager
import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.app.preparation import (
    chart_dates, checkbox_id, input_table, selected_inputs, snapshot_figure,
)
from flowmorrow.preparation import PreparationManager
from flowmorrow.storage.database import Database
from flowmorrow.storage import preparation as storage
from helpers import callback, find, lamah_preparation_fixture


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.db.close())
        lamah_preparation_fixture(self.db)
        self.rows, self.notes = storage.inputs(self.db, "gail", "1")
        self.ids = [r["id"] for r in self.rows if r["default"]]

    def save(self, ids=None, **kwargs):
        return self.db.prepare_measurements(self.ids if ids is None else ids, target="1", **kwargs)

    def test_upstream_defaults_and_weather_are_independent(self):
        self.assertEqual({r["station_id"] for r in self.rows}, {"1", "2", "3"})
        self.assertEqual(set(self.ids), {"lamah:10:qobs", "lamah:10:prec",
                                        "lamah:10:2m_temp", "lamah:10:swe", "lamah:20:qobs"})
        ids = ["lamah:10:qobs", "lamah:30:swe", "lamah:30:prec"]
        result = storage.preview(self.db, ids, "gail", "1")
        self.assertEqual(len(result["measurements"]), 3)
        self.assertTrue(all(r["unit"] == "mm" for r in result["measurements"][1:]))

    def test_coverage_is_per_variable_not_all_15_weather_fields(self):
        weather = [r for r in self.rows if r["station_id"] == "1" and r["kind"] == "weather"]
        self.assertEqual([r["valid_count"] for r in weather], [6, 5, 5])
        result = storage.preview(self.db, self.ids, "gail", "1")
        self.assertEqual((result["first_day"], result["last_day"]),
                         ("2024-01-01 01:00:00", "2024-01-01 04:00:00"))
        self.assertNotIn("limits", result)
        self.assertNotIn("common_first", result)
        self.assertNotIn("common_last", result)
        self.assertEqual(result["complete_hours"], 1)
        q = next(r for r in result["measurements"] if r["role"] == "target")
        self.assertEqual((q["valid_count"], q["missing_count"], q["longest_gap"]), (2, 2, 2))
        self.assertNotIn("gaps", result)

    def test_date_endpoints_and_hourly_trim(self):
        full = storage.preview(self.db, self.ids, "gail", "1", "2024-01-01", "2024-01-01")
        self.assertEqual(full["step_count"], 4)
        trimmed = storage.preview(self.db, self.ids, "gail", "1",
                                  "2024-01-01 02:00:00", "2024-01-01 03:00:00")
        self.assertEqual(trimmed["step_count"], 2)
        with self.assertRaisesRegex(ValueError, "whole UTC hours"):
            storage.preview(self.db, self.ids, "gail", "1", "2024-01-01 02:30:00")
        with self.assertRaisesRegex(ValueError, "no hours"):
            storage.preview(self.db, self.ids, "gail", "1", "2025-01-01")

    def test_invalid_missing_and_foreign_inputs(self):
        for ids in ([], ["lamah:10:prec"], ["lamah:10:qobs", "lamah:40:prec"],
                    ["lamah:10:qobs", "lamah:999:qobs"]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                storage.preview(self.db, ids, "gail", "1")
        with self.assertRaises(ValueError):
            storage.preview(self.db, ["lamah:10:qobs", "lamah:20:qobs"], "isel", "1")
        self.db.execute("UPDATE lamah_b_weather_hourly SET swe=NULL WHERE gauge_id=10")
        with self.assertRaisesRegex(ValueError, "at least one"):
            self.save()

    def test_nonoverlapping_sources_reject_save_and_worker_can_retry(self):
        saved = self.save()
        self.db.execute("""
            UPDATE lamah_discharge_hourly
            SET observed_at=observed_at + INTERVAL '1 year' WHERE gauge_id=20
        """)
        manager = PreparationManager(self.db)
        manager.start(self.ids, target="1", background=False)
        self.assertFalse(manager.busy)
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "failed")
        self.assertEqual(self.db.prepared_summary(), saved)
        self.assertIn("no overlapping", manager.snapshot("gail")["run"]["message"])
        manager.start(["lamah:10:qobs"], target="1", background=False)
        self.assertEqual(manager.snapshot("gail")["run"]["status"], "success")

    def test_topology_missing_unchecked_and_cycles(self):
        self.db.execute("UPDATE stations SET lamah_upstream_station_ids=NULL WHERE id='1'")
        rows, notes = storage.inputs(self.db, "gail", "1")
        self.assertEqual({r["station_id"] for r in rows}, {"1"})
        self.assertIn("unavailable", " ".join(notes))
        self.db.execute("UPDATE stations SET lamah_upstream_station_ids='[\"2\"]' WHERE id='1'")
        self.db.apply_selection(["1", "3"])
        rows, _ = storage.inputs(self.db, "gail", "1")
        self.assertEqual({r["station_id"] for r in rows}, {"1", "3"})
        self.db.execute("UPDATE stations SET lamah_upstream_station_ids='[\"1\"]' WHERE id='3'")
        with self.assertRaisesRegex(ValueError, "Cycle"):
            storage.inputs(self.db, "gail", "1")

    def test_save_keeps_nulls_quality_provenance_sources_and_other_river(self):
        before = self.db.query("SELECT * FROM lamah_discharge_hourly ORDER BY ALL")
        self.db.prepare_measurements(["lamah:10:qobs"], "isel", target="1")
        other = self.db.prepared_summary("isel")
        saved = self.save()
        self.assertEqual((saved["source_type"], saved["target_station_id"]), ("lamah_b", "1"))
        self.assertEqual(saved["row_count"], 20)
        self.assertEqual(self.db.prepared_summary("isel"), other)
        self.assertEqual(self.db.query("SELECT * FROM lamah_discharge_hourly ORDER BY ALL"), before)
        rows = self.db.query("""
            SELECT * FROM prepared_observations WHERE river_id='gail'
              AND series_id='lamah:10:qobs' ORDER BY observed_at
        """)
        self.assertEqual([r["value"] for r in rows], [1, None, None, 4])
        self.assertEqual((rows[1]["ckhs"], rows[1]["qceq"], rows[1]["qcol"]), ("1", "2", "3"))
        self.assertEqual(rows[1]["import_run_id"], "import")
        self.assertIsNone(rows[2]["import_run_id"])
        self.assertNotIn("fill_method", rows[0])
        self.assertNotIn("source_value", rows[0])
        metadata = next(r for r in saved["measurements"] if r["parameter"] == "swe")
        self.assertEqual(json.loads(metadata["source_files"])[0]["sha256"], "fixture-checksum")
        self.db.execute("UPDATE lamah_discharge_hourly SET qobs=999")
        self.assertEqual(self.db.prepared_summary(), saved)
        self.assertEqual(self.db.prepared_chart_series(
            ["lamah:10:qobs"], "2024-01-01", "2024-01-01")[0]["value"], 1)

    def test_transaction_failure_and_stale_selection_preserve_snapshot(self):
        saved = self.save()
        original = self.db.transaction

        @contextmanager
        def fail_commit():
            with original() as con:
                yield con
                raise RuntimeError("simulated commit failure")

        with patch.object(self.db, "transaction", fail_commit), self.assertRaises(RuntimeError):
            self.save(["lamah:10:qobs"])
        self.assertEqual(self.db.prepared_summary(), saved)
        self.db.apply_selection(["1"])
        with self.assertRaises(ValueError):
            self.save()
        self.assertEqual(self.db.prepared_summary(), saved)

    def test_manager_progress_and_original_river(self):
        manager = PreparationManager(self.db)
        entered, release, finished = Event(), Event(), Event()
        original = self.db.prepare_measurements

        def gated(*args, **kwargs):
            entered.set()
            release.wait(5)
            try:
                return original(*args, **kwargs)
            finally:
                finished.set()

        with patch.object(self.db, "prepare_measurements", gated):
            manager.start(self.ids, target="1")
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(manager.snapshot("isel")["busy"])
                with self.assertRaisesRegex(ValueError, "already running"):
                    manager.start(["lamah:10:qobs"], "isel", target="1")
            finally:
                release.set()
                self.assertTrue(finished.wait(5))
                # Joining the test worker via the guard avoids timing-based sleeps.
                with manager.guard:
                    pass
        state = manager.snapshot("gail")
        self.assertEqual(state["run"]["status"], "success")
        self.assertEqual([s["status"] for s in state["run"]["steps"]], ["completed"] * 3)
        self.assertIsNone(manager.snapshot("isel")["saved"])

    def test_callback_preview_start_and_stale_scope(self):
        app = create_app(self.db)
        refresh = callback(app, "preparation-basins.children")
        table, context, notes, _, _ = refresh(
            "gail", "1", [], None, "", 0, "preparation", None, [], [])
        self.assertEqual(len(table.children[1].children), 3)
        values, controls = self.checkbox_values(table)
        review = callback(app, "preparation-preview.data")
        preview, summary, rows = review(values, context, None, None, "gail", "1", controls)
        self.assertEqual(len(rows), 5)
        self.assertEqual(len(summary.children), 2)
        start = callback(app, "preparation-request.data")
        with patch.object(app.flowmorrow_preparation, "start", return_value="run") as worker:
            request, error = start(1, preview, "gail", "1", values, context, None, None, controls)
            self.assertEqual((request["run_id"], error), ("run", ""))
            worker.assert_called_once_with(self.ids_sorted(), "gail", target="1", start=None, end=None)
            result = start(1, preview, "gail", "1", values, context, "2024-01-01", None, controls)
            self.assertIs(result[0], no_update)
            self.assertIn("preview", result[1])
        self.assertIsNone(review(values, context, None, None, "isel", "1", controls)[0])
        with self.assertRaises(ValueError):
            selected_inputs(values, controls, context, "isel", "1")

    def checkbox_values(self, table):
        controls = [checkbox_id(row["id"], "gail", "1")
                    for row in self.rows if row["valid_count"]]
        return [find(table, control).value for control in controls], controls

    def test_checkboxes_defaults_required_and_unavailable(self):
        table = input_table(self.rows, "gail", "1")
        values, controls = self.checkbox_values(table)
        context = {"river": "gail", "target": "1", "rows": self.rows}
        self.assertEqual(selected_inputs(values, controls, context, "gail", "1"), self.ids_sorted())
        required = find(table, checkbox_id("lamah:10:qobs", "gail", "1"))
        self.assertTrue(required.options[0]["disabled"])
        self.assertEqual(required.value, ["lamah:10:qobs"])
        self.assertEqual(required.options[0]["label"].className, "visually-hidden")
        self.assertEqual(required.options[0]["label"].children, "Station 1 · Discharge")
        values[controls.index(required.id)] = []
        with self.assertRaisesRegex(ValueError, "must remain selected"):
            selected_inputs(values, controls, context, "gail", "1")
        missing = [{**r, "valid_count": 0} if r["id"] == "lamah:20:swe" else r for r in self.rows]
        table = input_table(missing, "gail", "1")
        self.assertIsNone(find(table, checkbox_id("lamah:20:swe", "gail", "1")))
        cell = table.children[1].children[1].children[-1].children
        self.assertEqual(cell.children, "—")
        app_layout = create_app(self.db).layout
        self.assertIsNone(find(app_layout, "preparation-coverage"))
        self.assertIsNone(find(app_layout, "preparation-progress"))
        self.assertIsNotNone(find(app_layout, "preparation-chart"))

    def test_idle_status_is_empty_but_run_results_remain_visible(self):
        app = create_app(self.db)
        render = callback(app, "preparation-run-status.children")
        self.assertEqual(render(None, "gail", None)[1], "")
        app.flowmorrow_preparation.start(self.ids, target="1", background=False)
        self.assertEqual(render(None, "gail", None)[1], "Preparation complete.")

    def test_progress_reporting_is_global_and_never_waits_for_database(self):
        from flowmorrow.app.preparation import layout

        app = create_app(self.db)
        for component in ("preparation-request", "preparation-state", "preparation-poll"):
            self.assertIsNone(find(layout(), component))
            self.assertIsNotNone(find(app.layout, component))
        poll = callback(app, "preparation-state.data")
        render = callback(app, "preparation-run-status.children")
        state, disabled, flag = poll(None, 0, "gail", None)
        self.assertEqual((disabled, flag), (True, "false"))
        with patch.object(self.db, "prepared_summary", side_effect=AssertionError("DB read")):
            self.assertEqual(poll(None, 1, "gail", state), (no_update, True, "false"))
            self.assertEqual(render(None, "gail", state)[1], "")

    def test_save_remains_running_until_commit_then_polling_stops(self):
        saved = self.save()
        app = create_app(self.db)
        poll = callback(app, "preparation-state.data")
        render = callback(app, "preparation-run-status.children")
        entered, release = Event(), Event()
        original = self.db.transaction

        @contextmanager
        def held_commit():
            with original() as con:
                yield con
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Test did not release transaction")

        with patch.object(self.db, "transaction", held_commit):
            app.flowmorrow_preparation.start(["lamah:10:qobs"], target="1")
            try:
                self.assertTrue(entered.wait(5))
                state, disabled, flag = poll(None, 1, "gail", None)
                self.assertEqual((disabled, flag), (False, "true"))
                self.assertEqual(state["saved"], saved)
                self.assertEqual(state["run"]["steps"][-1]["status"], "running")
                with patch.object(self.db, "prepared_summary", side_effect=AssertionError("DB read")):
                    self.assertIn("Replacing", render(None, "gail", state)[1])
                    self.assertEqual(poll(None, 2, "isel", state)[1:], (False, "true"))
            finally:
                release.set()
                with app.flowmorrow_preparation.guard:
                    pass
        state, disabled, flag = poll(None, 3, "gail", None)
        self.assertEqual((disabled, flag), (True, "false"))
        self.assertEqual(state["run"]["status"], "success")
        self.assertTrue(all(s["status"] == "completed" for s in state["run"]["steps"]))
        self.assertNotEqual(state["saved"]["run_id"], saved["run_id"])
        self.assertEqual(render(None, "gail", state)[1], "Preparation complete.")

    def test_commit_failure_clears_save_indicator_retains_snapshot_and_allows_retry(self):
        saved = self.save()
        app = create_app(self.db)
        poll = callback(app, "preparation-state.data")
        original = self.db.transaction

        @contextmanager
        def failed_commit():
            with original() as con:
                yield con
                raise RuntimeError("simulated commit failure")

        with patch.object(self.db, "transaction", failed_commit):
            app.flowmorrow_preparation.start(["lamah:10:qobs"], target="1", background=False)
        state, disabled, flag = poll(None, 1, "gail", None)
        self.assertEqual((disabled, flag), (True, "false"))
        self.assertEqual(state["run"]["status"], "failed")
        self.assertEqual(state["run"]["steps"][-1]["status"], "failed")
        self.assertFalse(any(s["status"] == "running" for s in state["run"]["steps"]))
        self.assertEqual(state["saved"], saved)
        self.assertEqual(self.db.prepared_summary(), saved)
        self.assertFalse(any(e["step"] == "save" and e["status"] == "completed"
                             for e in state["run"]["events"]))
        app.flowmorrow_preparation.start(["lamah:10:qobs"], target="1", background=False)
        state, disabled, flag = poll(None, 2, "gail", state)
        self.assertEqual((state["run"]["status"], disabled, flag), ("success", True, "false"))

    def test_checkbox_refresh_retains_choices_only_in_same_scope(self):
        app = create_app(self.db)
        refresh = callback(app, "preparation-basins.children")
        context = {"river": "gail", "target": "1", "rows": self.rows}
        selected = {"lamah:10:qobs", "lamah:20:swe"}
        table = input_table(self.rows, "gail", "1", selected)
        values, controls = self.checkbox_values(table)
        table, updated, *_ = refresh(
            "gail", "1", [], None, "", 0, "preparation", context, values, controls)
        values, controls = self.checkbox_values(table)
        self.assertEqual(selected_inputs(values, controls, updated, "gail", "1"), sorted(selected))
        switched, updated, *_ = refresh(
            "isel", "1", [], None, "", 0, "preparation", context, values, controls)
        for variable in storage.VARIABLES:
            checkbox = find(switched, checkbox_id(f"lamah:10:{variable}", "isel", "1"))
            self.assertEqual(checkbox.value, [f"lamah:10:{variable}"])
        with self.assertRaisesRegex(ValueError, "current river"):
            selected_inputs(values, controls, updated, "isel", "1")

    def ids_sorted(self):
        return sorted(self.ids)

    def test_snapshot_chart_has_separate_panels_and_gaps(self):
        saved = self.save()
        rows = self.db.prepared_chart_series(self.ids, "2024-01-01", "2024-01-01")
        figure = snapshot_figure(rows, saved["measurements"])
        self.assertEqual(len({t.yaxis for t in figure.data}), 4)
        self.assertTrue(all(t.connectgaps is False for t in figure.data))
        self.assertTrue(any(None in t.y for t in figure.data))
        self.assertEqual(chart_dates(saved, full=True), ("2024-01-01", "2024-01-01"))

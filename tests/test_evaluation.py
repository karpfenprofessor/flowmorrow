"""Offline saved-model replay, leakage, chart and callback regression coverage."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dash import no_update
import numpy as np

from flowmorrow.app import create_app
from flowmorrow.app.evaluation import lead_chart, replay_chart
from flowmorrow.forecasting.evaluation import chart_window, date_window, model_options, replay
from flowmorrow.forecasting.training import (
    TrainingManager, build_rows, read_snapshot, saved_model,
)
from flowmorrow.storage.database import Database
from test_app import find
from test_training import seed_snapshot


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db.close)
        seed_snapshot(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            manager = TrainingManager(self.db)
            manager.start("gail", "212647", "fixture", background=False)
        self.assertEqual(manager.snapshot("gail", "212647")["run"]["status"], "success")
        self.manifest = saved_model(self.db, "gail", "212647")
        self.filename = self.manifest["model_file"]
        context = patch("flowmorrow.app.evaluation.ctx", SimpleNamespace(triggered_id=None))
        context.start()
        self.addCleanup(context.stop)

    def predict(self, cutoff="2024-01-04 05:00:00"):
        return replay(self.db, "gail", "212647", self.filename, cutoff)

    def test_select_model_replays_exact_inputs_and_keeps_other_configuration(self):
        manager = TrainingManager(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            manager.start("gail", "212647", "fixture", background=False, selected_series=[])
        reduced = saved_model(self.db, "gail", "212647")
        self.assertNotEqual(reduced["configuration_id"], self.manifest["configuration_id"])
        self.assertEqual(reduced["inputs"]["weather"], [])
        self.assertEqual(reduced["inputs"]["upstream"], [])
        self.assertTrue(np.all(np.isfinite(self.predict()["predicted"])))
        result = replay(self.db, "gail", "212647", reduced["model_file"], "2024-01-04 05:00:00")
        self.assertEqual(len(result["predicted"]), 60)
        app = create_app(self.db)
        refresh = next(v["callback"].__wrapped__ for key, v in app.callback_map.items()
                       if "evaluation-context.data" in key)
        first = refresh("gail", "hourly", "model", "evaluation", None,
                        0, 0, 0, 0, None, None, None)
        self.assertEqual(len(first[7]), 2)
        switched = refresh("gail", "hourly", "model", "evaluation", "212647",
                           0, 0, 0, 0, first[4], first[5], first[3],
                           self.manifest["configuration_id"])
        self.assertEqual(switched[3]["model_file"], self.filename)
        render = next(v["callback"].__wrapped__ for key, v in app.callback_map.items()
                      if "evaluation-chart.figure" in key)
        figure, _, _, cards = render(switched[3], first[4], first[5], None,
                                    "gail", "hourly", "212647", None,
                                    self.manifest["configuration_id"])
        self.assertEqual(len(figure.data), 4)
        self.assertTrue(cards)

    def test_feature_parity_at_sampled_cutoff_and_any_hour_support(self):
        _, inputs, observations = read_snapshot(self.db, "gail", "212647", "fixture")
        sampled = build_rows(observations, inputs)
        window = observations[
            (observations.observed_at >= "2024-01-01 06:00:00")
            & (observations.observed_at <= "2024-01-06 17:00:00")]
        inference = build_rows(window, inputs, self.manifest["settings"],
                               cutoff="2024-01-04 05:00:00")
        mask = sampled["cutoff_time"] == np.datetime64("2024-01-04T05:00")
        self.assertEqual(inference["feature_columns"], sampled["feature_columns"])
        np.testing.assert_array_equal(inference["x"], sampled["x"][mask])
        result = self.predict("2024-01-04 06:00:00")  # Not on the seven-hour training stride.
        self.assertEqual(len(result["predicted"]), 60)
        self.assertEqual(result["times"][0], np.datetime64("2024-01-04T07:00"))
        self.assertEqual(result["times"][-1], np.datetime64("2024-01-06T18:00"))
        self.assertTrue(np.all(np.isfinite(result["predicted"])))

    def test_future_discharge_does_not_change_predictions_or_require_labels(self):
        original = self.predict()
        self.db.execute("""
            UPDATE prepared_observations SET value=NULL
            WHERE series_id IN ('target','upstream') AND observed_at>'2024-01-04 05:00:00'
        """)
        after = self.predict()
        np.testing.assert_array_equal(original["predicted"], after["predicted"])
        self.assertEqual(len(after["times"]), 60)

    def test_replay_is_read_only(self):
        before = self.db.query("SELECT * FROM prepared_observations ORDER BY series_id, observed_at")
        path = Path(self.manifest["model_path"]).parent / "current.json"
        manifest_bytes = path.read_bytes()
        self.predict()
        self.assertEqual(before, self.db.query(
            "SELECT * FROM prepared_observations ORDER BY series_id, observed_at"))
        self.assertEqual(manifest_bytes, path.read_bytes())

    def test_boundary_missing_cutoff_stale_model_and_snapshot_checks(self):
        for cutoff in ("2024-01-01 00:00:00", "2024-01-30 23:00:00"):
            with self.assertRaisesRegex(ValueError, "full history"):
                self.predict(cutoff)
        with self.assertRaisesRegex(ValueError, "hourly discharge"):
            self.predict("2024-01-04 05:30:00")
        with self.assertRaisesRegex(ValueError, "model changed"):
            replay(self.db, "gail", "212647", "old-model", "2024-01-04 05:00:00")
        self.db.execute("""
            UPDATE prepared_observations SET value=NULL
            WHERE series_id='target' AND observed_at='2024-01-04 05:00:00'
        """)
        with self.assertRaisesRegex(ValueError, "No valid target"):
            self.predict()
        self.db.execute("UPDATE prepared_datasets SET run_id='new'")
        with self.assertRaisesRegex(ValueError, "Preparation changed"):
            self.predict()

    def test_feature_contract_validation(self):
        with patch("flowmorrow.forecasting.evaluation.load_model") as load:
            load.return_value = (SimpleNamespace(feature_name=lambda: ["wrong"]), self.manifest)
            with self.assertRaisesRegex(ValueError, "feature order"):
                self.predict()

    def test_chart_axes_weather_bars_gaps_predictions_and_holdout_metrics(self):
        self.db.execute("""
            DELETE FROM prepared_observations
            WHERE series_id='target' AND observed_at='2024-01-04 00:00:00'
        """)
        manifest, inputs, observations, start, end = chart_window(
            self.db, "gail", "212647", self.filename, "2024-01-04", "2024-01-06")
        chart = replay_chart(inputs, observations, start, end, "scope", self.predict())
        self.assertEqual(len(chart.data[0].x), 72)
        self.assertTrue(np.isnan(chart.data[0].y[0]))
        self.assertFalse(chart.data[0].connectgaps)
        self.assertIs(chart.data[1].visible, True)
        self.assertEqual(chart.data[2].type, "bar")
        self.assertEqual(chart.data[2].yaxis, "y3")
        self.assertEqual(chart.data[3].yaxis, "y2")
        self.assertEqual(chart.data[3].visible, "legendonly")
        self.assertEqual(len(chart.data[4].x), 61)  # Cutoff plus all leads.
        self.assertIn("Predicted discharge", chart.data[4].name)
        self.assertEqual(len(set(chart.data[5].y)), 1)
        chart.to_json()  # Datetime/numpy values must serialize for Dash.
        figure, cards = lead_chart(manifest)
        self.assertEqual(len(figure.data[0].x), 60)
        self.assertEqual(figure.data[0].y[0], manifest["metrics"]["by_lead"]["1"]["mae"])
        self.assertEqual(len(cards), 3)
        # Longer custom windows are valid; only reversed dates are rejected.
        _, _, _, first, last = chart_window(
            self.db, "gail", "212647", self.filename, "2024-01-01", "2024-02-15")
        self.assertEqual((last - first).days, 45)
        with self.assertRaisesRegex(ValueError, "end date"):
            chart_window(self.db, "gail", "212647", self.filename, "2024-01-05", "2024-01-04")

    def test_trace_uids_are_stable_and_css_safe_for_provider_series_ids(self):
        _, inputs, observations, start, end = chart_window(
            self.db, "gail", "212647", self.filename, "2024-01-04", "2024-01-06")
        renames = {
            "target": "212647:discharge:hourly",
            "upstream": "212613:discharge:hourly",
            "rain": "geosphere:1:klima-v2-1h:rr",
            "temp": "geosphere:1:klima-v2-1h:tl",
        }
        inputs = {
            **inputs,
            "target": {**inputs["target"], "series_id": renames[inputs["target"]["series_id"]]},
            "upstream": [{**row, "series_id": renames[row["series_id"]]} for row in inputs["upstream"]],
            "weather": [{**row, "series_id": renames[row["series_id"]]} for row in inputs["weather"]],
        }
        observations = observations.assign(series_id=observations["series_id"].map(renames))
        first = replay_chart(inputs, observations, start, end, "scope")
        second = replay_chart(inputs, observations, start, end, "scope")
        uids = [trace.uid for trace in first.data]
        self.assertTrue(uids)
        self.assertTrue(all(re.fullmatch(r"series-[0-9a-f]{16}", uid) for uid in uids))
        self.assertEqual(len(uids), len(set(uids)))
        self.assertEqual(uids, [trace.uid for trace in second.data])

    def test_downstream_references_are_hidden_and_not_model_inputs(self):
        self.db.execute("""
            INSERT INTO prepared_measurements
                (river_id, frequency, series_id, station_id, station_name, parameter,
                 unit, kind, valid_count, missing_count, time_basis)
            SELECT river_id, frequency, 'reference', '212670', 'Rattendorf',
                parameter, unit, kind, valid_count, missing_count, time_basis
            FROM prepared_measurements WHERE series_id='target'
        """)
        self.db.execute("""
            INSERT INTO prepared_observations
                (river_id, frequency, series_id, observed_at, value, fill_method)
            SELECT river_id, frequency, 'reference', observed_at, value * 2, fill_method
            FROM prepared_observations WHERE series_id='target'
        """)
        manifest, inputs, observations, start, end = chart_window(
            self.db, "gail", "212647", self.filename, "2024-01-04", "2024-01-06")
        chart = replay_chart(inputs, observations, start, end, "scope")
        self.assertEqual(inputs["downstream"][0]["station_id"], "212670")
        self.assertEqual(chart.data[-1].visible, "legendonly")
        self.assertIn("not a model input", chart.data[-1].name)
        self.assertNotIn("downstream", manifest["inputs"])
        self.assertEqual(len(self.predict()["predicted"]), 60)

    def test_adjacent_windows_and_overlapping_station_dates(self):
        manifest = {**self.manifest, "first_at": "2024-01-01", "last_at": "2024-04-15"}
        self.assertEqual(date_window(manifest), ("2024-01-01", "2024-01-10"))
        self.assertEqual(date_window(manifest, "2024-01-01", "2024-01-10", "next"),
                         ("2024-01-11", "2024-01-20"))
        self.assertEqual(date_window(manifest, "2024-01-11", "2024-01-20", "previous"),
                         ("2024-01-01", "2024-01-10"))
        self.assertEqual(date_window(manifest, "2024-03-31", "2024-04-09", "next"),
                         ("2024-04-10", "2024-04-15"))
        self.assertEqual(date_window(manifest, "2024-01-01", "2024-01-10", "previous"),
                         ("2024-01-01", "2024-01-01"))
        self.assertEqual(date_window(manifest, "2024-01-05", "2024-01-15"),
                         ("2024-01-05", "2024-01-15"))
        self.assertEqual(date_window(manifest, "2023-12-25", "2024-01-15"),
                         ("2024-01-01", "2024-01-15"))

    def test_navigation_callbacks_and_station_refresh_preserve_dates(self):
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            TrainingManager(self.db).start("gail", "212613", "fixture", background=False)
        app = create_app(self.db)
        refresh = next(v["callback"].__wrapped__ for key, v in app.callback_map.items()
                       if "evaluation-context.data" in key)
        navigate = next(v["callback"].__wrapped__ for key, v in app.callback_map.items()
                        if "evaluation-previous.disabled" in key)
        previous = {"river": "gail", "target": "212647"}
        updated = refresh("gail", "hourly", "model", "evaluation", "212613", 0, 0,
                          0, 0, "2024-01-05", "2024-01-12", previous)
        self.assertEqual(updated[3]["target"], "212613")
        self.assertIs(updated[4], no_update)
        self.assertIs(updated[5], no_update)
        self.assertEqual(navigate(updated[3], "2024-01-01", "2024-01-30"), (True, True))
        self.assertEqual(navigate(updated[3], "2024-01-05", "2024-01-12"), (False, False))
        with patch("flowmorrow.app.evaluation.ctx", SimpleNamespace(triggered_id="evaluation-next")):
            forward = refresh("gail", "hourly", "model", "evaluation", "212613", 0, 0,
                              0, 1, "2024-01-05", "2024-01-12", updated[3])
        self.assertEqual(forward[4:6], ("2024-01-13", "2024-01-22"))
        with patch("flowmorrow.app.evaluation.ctx", SimpleNamespace(triggered_id="evaluation-previous")):
            backward = refresh("gail", "hourly", "model", "evaluation", "212613", 0, 0,
                               1, 1, "2024-01-13", "2024-01-30", updated[3])
        self.assertEqual(backward[4:6], ("2024-01-03", "2024-01-12"))

    def test_ui_scope_click_replay_and_frequency(self):
        self.assertEqual(model_options(self.db, "isel"), [])
        app = create_app(self.db)
        self.assertIsNotNone(find(app.layout, "evaluation-chart"))

        def callback(output):
            return next(v["callback"].__wrapped__ for key, v in app.callback_map.items() if output in key)

        refresh = callback("evaluation-context.data")
        options, selected, disabled, context, start, end, status, models, model_id, model_disabled = refresh(
            "gail", "hourly", "model", "evaluation", None, 0, 0, 0, 0, None, None, None)
        self.assertEqual(selected, "212647")
        self.assertFalse(disabled)
        self.assertFalse(model_disabled)
        self.assertEqual(models[0]["value"], model_id)
        self.assertIn("fixture", status)
        render = callback("evaluation-chart.figure")
        with patch("flowmorrow.app.evaluation.ctx", SimpleNamespace(triggered_id=None)):
            initial = render(context, start, end, None, "gail", "hourly", selected)
        self.assertEqual(len(initial[0].data), 4)
        with patch("flowmorrow.app.evaluation.ctx", SimpleNamespace(triggered_id="evaluation-chart")):
            clicked = render(context, start, end, {
                "points": [{"x": "2024-01-04 05:00:00", "customdata": ["temperature"]},
                           {"x": "2024-01-04 05:00:00", "customdata": ["discharge"]}]},
                "gail", "hourly", selected)
            self.assertEqual(len(clicked[0].data), 6)
            self.assertIn("60 hourly discharge", clicked[1])
            ignored = render(context, start, end, {
                "points": [{"x": "2024-01-04 05:00:00", "customdata": ["temperature"]}]},
                "gail", "hourly", selected)
            self.assertTrue(all(value is no_update for value in ignored))
        switched = render(context, start, end, None, "isel", "hourly", selected)
        self.assertEqual(len(switched[0].data), 0)
        daily = refresh("gail", "daily", "model", "evaluation", selected, 0, 0,
                        0, 0, start, end, context)
        self.assertTrue(daily[2])
        self.assertIsNone(daily[3])
        self.assertIn("Switch to Hourly", daily[6])
        unchanged = refresh("gail", "hourly", "model", "evaluation", selected, 0, 0,
                            0, 0, start, end, context)
        self.assertIs(unchanged[3], no_update)
        self.db.execute("UPDATE prepared_datasets SET run_id='new'")
        updated = refresh("gail", "hourly", "model", "evaluation", selected, 0, 1,
                          0, 0, start, end, context)
        self.assertEqual(updated[3]["current_preparation_run_id"], "new")
        with patch("flowmorrow.app.evaluation.ctx", SimpleNamespace(triggered_id=None)):
            stale = render(updated[3], start, end, None, "gail", "hourly", selected)
        self.assertIn("Retrain", stale[1])


if __name__ == "__main__":
    unittest.main()

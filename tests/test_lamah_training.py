"""Active LamaH training: saved-snapshot inputs, issue-time features and model pairs."""

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dash import no_update
import numpy as np

from helpers import callback, find, lamah_training_fixture
from flowmorrow.app import create_app
from flowmorrow.app.training import input_preview
from flowmorrow.forecasting.training import (
    TrainingManager, build_rows, configuration_id, load_model, model_directory,
    read_snapshot, resolve_inputs, row_counts, saved_model, selectable_measurements,
    target_options,
)
from flowmorrow.storage.database import Database


class LamaHTrainingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db.close)
        self.ids = lamah_training_fixture(self.db)
        self.summary = self.db.prepared_summary("gail")

    def rows(self, **settings):
        summary, inputs, observations = read_snapshot(self.db, "gail", "1", "snapshot")
        return build_rows(observations, inputs, settings)

    def train(self, manager=None):
        manager = manager or TrainingManager(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            manager.start("gail", "1", "snapshot", background=False)
        self.assertEqual(manager.snapshot("gail", "1")["run"]["status"], "success")
        return saved_model(self.db, "gail", "1")

    def test_snapshot_is_the_only_authority_for_inputs_and_target(self):
        self.db.apply_selection([], "gail")
        self.db.execute("UPDATE stations SET lamah_upstream_station_ids='[]'")
        self.assertEqual(target_options(self.summary, "gail"), [{"label": "Station 1", "value": "1"}])
        inputs = resolve_inputs(self.summary, "gail", "1")
        self.assertEqual(len(inputs["upstream"]), 1)
        self.assertEqual(len(inputs["weather"]), 3)
        self.assertTrue(input_preview(self.summary, "gail", "1")[0])
        target_only = resolve_inputs(self.summary, "gail", "1", [])
        self.assertEqual(target_only["weather"], [])
        self.assertEqual(target_only["upstream"], [])
        with self.assertRaisesRegex(ValueError, "target saved"):
            resolve_inputs(self.summary, "gail", "2")
        with self.assertRaisesRegex(ValueError, "no longer available"):
            resolve_inputs(self.summary, "gail", "1", ["lamah:30:qobs"])
        self.assertEqual(len(selectable_measurements(self.summary, "gail", "1")), 4)
        self.assertEqual(configuration_id(inputs), configuration_id(
            resolve_inputs(self.summary, "gail", "1", list(reversed(self.ids[1:])))))

    def test_features_use_completed_intervals_and_no_future_discharge_or_swe(self):
        rows = self.rows(max_lead_hours=3)
        cutoff = np.datetime64("2024-01-04T07:00")  # Last completed interval starts at 06:00.
        index = np.flatnonzero((rows["cutoff_time"] == cutoff) & (rows["x"][:, 0] == 1))[0]
        columns = rows["feature_columns"]
        features = dict(zip(columns, rows["x"][index]))
        self.assertAlmostEqual(features["s0_q_lag_0h"], 10 + 78 * .01 + np.sin(78 / 12), places=5)
        self.assertEqual(rows["target_time"][index], cutoff + np.timedelta64(1, "h"))
        self.assertTrue(any("swe_now" in name for name in columns))
        self.assertTrue(any("rain_to_lead" in name for name in rows["future_features"]))
        self.assertFalse(any("swe" in name for name in rows["future_features"]))
        self.db.execute("""
            UPDATE prepared_observations SET value=9999 WHERE series_id IN
                ('lamah:10:qobs','lamah:20:qobs','lamah:10:swe')
                AND observed_at='2024-01-04 07:00:00'
        """)
        changed = self.rows(max_lead_hours=3)
        np.testing.assert_array_equal(rows["x"][index], changed["x"][index])
        self.assertEqual(changed["target"][index], 9999)
        self.db.execute("""
            UPDATE prepared_observations SET value=NULL WHERE series_id='lamah:10:prec'
                AND observed_at='2024-01-04 07:00:00'
        """)
        missing = self.rows(max_lead_hours=3)
        rain = next(i for i, name in enumerate(columns) if name.endswith("rain_to_lead"))
        self.assertTrue(np.isnan(missing["x"][index, rain]))

    def test_pair_is_reloadable_and_scored_on_identical_chronological_rows(self):
        manifest = self.train()
        metrics = manifest["metrics"]
        history = metrics["history_only"]
        rows = self.rows()
        counts = row_counts(rows, self.summary)
        self.assertTrue(counts["sufficient"])
        for key in ("train_rows", "test_rows", "split_at", "train_cutoffs", "test_cutoffs"):
            self.assertEqual(metrics[key], history[key])
            self.assertEqual(metrics[key], counts[key])
        self.assertLess(metrics["test_cutoffs"], metrics["test_rows"])
        split = np.datetime64(metrics["split_at"])
        self.assertTrue(np.all(rows["target_time"][rows["target_time"] < split] < split))
        booster, restored = load_model(self.db, "gail", "1")
        history_booster, history_manifest = load_model(self.db, "gail", "1", history_only=True)
        self.assertEqual(booster.num_feature(), len(restored["feature_columns"]))
        self.assertLess(history_booster.num_feature(), booster.num_feature())
        keep = [i for i, name in enumerate(rows["feature_columns"])
                if name in history_manifest["feature_columns"]]
        self.assertTrue(np.all(np.isfinite(history_booster.predict(rows["x"][:, keep]))))
        self.assertEqual(manifest["preparation_run_id"], "snapshot")
        self.assertIn("no filling", manifest["missing_policy"])

    def test_failed_pair_publication_preserves_both_previous_models(self):
        previous = self.train()
        with patch("flowmorrow.forecasting.training.os.replace", side_effect=OSError("disk failure")):
            manager = TrainingManager(self.db)
            with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                       {"n_estimators": 2, "n_jobs": 1, "verbosity": -1}):
                manager.start("gail", "1", "snapshot", background=False)
        self.assertEqual(manager.snapshot("gail", "1")["run"]["status"], "failed")
        current = saved_model(self.db, "gail", "1")
        self.assertEqual(previous["model_file"], current["model_file"])
        self.assertEqual(previous["history_model_file"], current["history_model_file"])
        directory = model_directory(self.db, "gail", "1") / f"config-{current['configuration_id']}"
        unrelated = directory / "notes.txt"
        unrelated.write_text("keep", encoding="utf-8")
        self.train()
        self.assertEqual(len(list(directory.glob("*.lightgbm.txt"))), 2)
        self.assertTrue(unrelated.exists())
        with self.assertRaises(ValueError):
            model_directory(self.db, "gail", "../outside")

    def test_target_only_and_isel_work_without_any_curated_mapping(self):
        self.db.prepare_measurements(["lamah:10:qobs"], "isel", target="1", run_id="isel-snapshot")
        manager = TrainingManager(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 2, "n_jobs": 1, "verbosity": -1}):
            manager.start("isel", "1", "isel-snapshot", background=False, selected_series=[])
        self.assertEqual(manager.snapshot("isel", "1")["run"]["status"], "success")
        manifest = saved_model(self.db, "isel", "1")
        self.assertEqual(manifest["future_feature_columns"], [])
        self.assertEqual(manifest["metrics"]["mae"], manifest["metrics"]["history_only"]["mae"])

    def test_callbacks_lock_target_reject_stale_scope_and_keep_global_polling(self):
        app = create_app(self.db)
        refresh = callback(app, "training-context.data")
        context, options, target, disabled = refresh("gail", "model", "training", None, 0, None, None)
        self.assertTrue(disabled)
        self.assertEqual(target, "1")
        self.assertEqual(len(options), 1)
        picker = callback(app, "training-measurements.options")
        _, selected, scope = picker(context, target, None, [])
        self.assertEqual(set(selected), set(self.ids[1:]))
        start = callback(app, "training-request.data")
        result = start(1, "isel", target, context, selected, scope)
        self.assertIs(result[0], no_update)
        self.assertIn("scope changed", result[1])
        poll = callback(app, "training-poll.disabled")
        app.flowmorrow_training.guard.acquire()
        try:
            self.assertEqual(poll(None, 1)[:2], (False, "true"))
            # Global poll has no dependency on tab contents or selected river.
            entry = next(v for k, v in app.callback_map.items() if "training-poll.disabled" in k)
            self.assertEqual({d["id"] for d in entry["inputs"]},
                             {"training-request", "training-poll"})
        finally:
            app.flowmorrow_training.guard.release()
        self.assertEqual(poll(None, 2)[:2], (True, "false"))
        self.assertIsNotNone(find(app.layout, "training-check"))
        self.train()
        self.db.execute("UPDATE prepared_datasets SET run_id='replacement' WHERE river_id='gail'")
        new_context, *_ = refresh("gail", "model", "training", None, 1, context, "1")
        rendered = callback(app, "training-start.disabled")(
            new_context, "1", "gail", None, 0, 0, selected)
        self.assertIn("older preparation", str(rendered[4]))
        with self.assertRaisesRegex(ValueError, "Preparation changed"):
            read_snapshot(self.db, "gail", "1", "snapshot")


if __name__ == "__main__":
    unittest.main()

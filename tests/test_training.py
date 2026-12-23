"""Offline drainage, SQL feature, training artifact and Dash callback coverage."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from dash import no_update
import numpy as np

from flowmorrow.app import create_app
from flowmorrow.app.training import input_preview
from flowmorrow.drainage import upstream_gauges
from flowmorrow.forecasting.training import (
    TrainingManager, build_rows, fit_model, load_model, model_directory,
    publish_model, read_snapshot, resolve_inputs, saved_model, saved_models, target_options,
)
from flowmorrow.storage.database import Database
from test_app import find


def seed_snapshot(db, hours=720):
    """A published snapshot without source catalogue rows, selections or network."""
    db.execute("""
        INSERT INTO prepared_datasets
            (river_id, frequency, run_id, created_at, first_at, last_at,
             measurement_count, step_count, row_count, missing_count, time_basis)
        VALUES ('gail', 'hourly', 'fixture', '2024-01-01', '2024-01-01',
            TIMESTAMP '2024-01-01' + ? * INTERVAL '1 hour', 4, ?, ?, 0, 'UTC')
    """, [hours - 1, hours, hours * 4])
    for sid, station, name, parameter, unit, kind in [
        ("target", "212647", "Mauthen", "discharge", "m³/s", "water"),
        ("upstream", "212613", "Maria Luggau-Moos", "discharge", "m³/s", "water"),
        ("rain", "geosphere:1", "Weather", "precipitation", "mm", "weather"),
        ("temp", "geosphere:1", "Weather", "air_temperature", "°C", "weather"),
    ]:
        db.execute("""
            INSERT INTO prepared_measurements
                (river_id, frequency, series_id, station_id, station_name, parameter,
                 unit, kind, valid_count, missing_count, time_basis)
            VALUES ('gail', 'hourly', ?, ?, ?, ?, ?, ?, ?, 0, 'UTC')
        """, [sid, station, name, parameter, unit, kind, hours])
        db.execute("""
            INSERT INTO prepared_observations
                (river_id, frequency, series_id, observed_at, value)
            SELECT 'gail', 'hourly', ?, TIMESTAMP '2024-01-01' + h * INTERVAL '1 hour',
                CASE ? WHEN 'discharge' THEN 10 + h * 0.01 + sin(h / 10.0)
                    WHEN 'precipitation' THEN 1 ELSE 5 + sin(h / 24.0) END
            FROM range(?) t(h)
        """, [sid, parameter, hours])


class TrainingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db.close)
        seed_snapshot(self.db)
        self.summary = self.db.prepared_summary("gail", "hourly")

    def data(self, settings=None):
        summary, inputs, observations = read_snapshot(self.db, "gail", "212647", "fixture")
        return summary, inputs, build_rows(observations, inputs, settings)

    def callback(self, app, output):
        return next(v["callback"].__wrapped__ for key, v in app.callback_map.items() if output in key)

    def test_measurement_selections_save_and_replace_only_matching_configuration(self):
        manager = TrainingManager(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            manager.start("gail", "212647", "fixture", background=False,
                          selected_series=["upstream", "rain", "temp"])
            full = saved_model(self.db, "gail", "212647")
            manager.start("gail", "212647", "fixture", background=False,
                          selected_series=["rain", "upstream"])
            reduced = saved_model(self.db, "gail", "212647")
            self.assertEqual(len(saved_models(self.db, "gail", "212647")), 2)
            self.assertFalse(any("temperature" in name for name in reduced["feature_columns"]))
            self.assertEqual([row["series_id"] for row in reduced["inputs"]["weather"]], ["rain"])
            manager.start("gail", "212647", "fixture", background=False,
                          selected_series=["upstream", "rain"])
        models = saved_models(self.db, "gail", "212647")
        self.assertEqual(len(models), 2)
        replaced = saved_model(self.db, "gail", "212647", reduced["configuration_id"])
        self.assertNotEqual(replaced["model_file"], reduced["model_file"])
        self.assertFalse(Path(reduced["model_path"]).exists())
        self.assertTrue(Path(full["model_path"]).exists())
        with patch("flowmorrow.forecasting.training.os.replace", side_effect=OSError("disk failure")):
            manager.start("gail", "212647", "fixture", background=False,
                          selected_series=["rain", "upstream"])
        self.assertEqual(saved_model(self.db, "gail", "212647", reduced["configuration_id"])["model_file"],
                         replaced["model_file"])
        with self.assertRaisesRegex(ValueError, "no longer available"):
            resolve_inputs(self.summary, "gail", "212647", ["unknown"])
        self.assertEqual(self.db.prepared_summary("gail", "hourly"), self.summary)

    def test_legacy_model_is_discovered_and_retained_when_training_another_selection(self):
        manager = TrainingManager(self.db)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            manager.start("gail", "212647", "fixture", background=False)
            full = saved_model(self.db, "gail", "212647")
            root = model_directory(self.db, "gail", "212647")
            artifact = Path(full["model_path"])
            artifact.rename(root / artifact.name)
            (artifact.parent / "current.json").rename(root / "current.json")
            legacy = saved_model(self.db, "gail", "212647")
            load_model(self.db, "gail", "212647", legacy["configuration_id"])
            manager.start("gail", "212647", "fixture", background=False, selected_series=[])
        self.assertEqual(len(saved_models(self.db, "gail", "212647")), 2)
        self.assertTrue(Path(legacy["model_path"]).exists())

    def test_measurement_picker_defaults_preserves_and_resets_with_scope(self):
        app = create_app(self.db)
        picker = self.callback(app, "training-measurements.options")
        context = {"river": "gail", "frequency": "hourly", "summary": self.summary}
        options, values, scope = picker(context, "212647", None, [])
        self.assertEqual(set(values), {"upstream", "rain", "temp"})
        self.assertEqual(picker(context, "212647", scope, ["rain"])[1], ["rain"])
        self.assertEqual(picker(context, "212613", scope, ["rain"])[1], ["temp", "rain"])
        start = self.callback(app, "training-request.data")
        with patch.object(app.flowmorrow_training, "start", return_value="run") as worker:
            request, error = start(1, "gail", "hourly", "212647", context, [], scope)
            self.assertEqual(error, "")
            worker.assert_called_once_with("gail", "212647", "fixture", "hourly", selected_series=[])
        self.assertEqual(start(1, "gail", "hourly", "212647", context, [], None)[0], no_update)

    def test_upstream_resolution_is_transitive_and_confluence_aware(self):
        self.assertEqual(upstream_gauges("gail", "212787"),
                         ["212613", "212647", "212670", "212753", "212761"])
        self.assertEqual(upstream_gauges("gail", "212753"), ["212613", "212647", "212670"])
        self.assertEqual(upstream_gauges("gail", "212613"), [])
        for river, target in [("isel", "212647"), ("gail", "unknown")]:
            with self.assertRaisesRegex(ValueError, "no configured"):
                upstream_gauges(river, target)

    def test_options_and_inputs_use_prepared_snapshot_not_catalogue(self):
        self.assertEqual(input_preview(self.summary, "gail", None, "hourly"), (False, ""))
        self.assertEqual([o["value"] for o in target_options(self.summary, "gail")],
                         ["212613", "212647"])
        inputs = resolve_inputs(self.summary, "gail", "212647")
        self.assertEqual([r["station_id"] for r in inputs["upstream"]], ["212613"])
        self.assertEqual(len(inputs["weather"]), 2)
        headwater = resolve_inputs(self.summary, "gail", "212613")
        self.assertEqual(headwater["upstream"], [])
        self.assertFalse(input_preview(self.summary, "gail", "212647", "daily")[0])
        self.assertIn("No drainage", input_preview(None, "isel", None, "hourly")[1])

    def test_missing_ambiguous_weather_and_timezone_validation(self):
        self.db.execute("UPDATE prepared_measurements SET valid_count=0 WHERE series_id='upstream'")
        summary = self.db.prepared_summary("gail", "hourly")
        with self.assertRaisesRegex(ValueError, "212613"):
            resolve_inputs(summary, "gail", "212647")
        self.db.execute("UPDATE prepared_measurements SET valid_count=720")
        self.db.execute("UPDATE prepared_datasets SET time_basis='unspecified wall-clock'")
        with self.assertRaisesRegex(ValueError, "UTC"):
            resolve_inputs(self.db.prepared_summary("gail", "hourly"), "gail", "212647")
        self.summary["measurements"] = [row for row in self.summary["measurements"]
                                        if row["parameter"] != "air_temperature"]
        with self.assertRaisesRegex(ValueError, "temperature"):
            resolve_inputs(self.summary, "gail", "212647")

    def test_stale_snapshot_and_frequency_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Preparation changed"):
            read_snapshot(self.db, "gail", "212647", "old")
        manager = TrainingManager(self.db)
        with self.assertRaisesRegex(ValueError, "Hourly"):
            manager.start("gail", "212647", "fixture", frequency="daily")
        manager.start("gail", "212647", "stale", background=False)
        self.assertEqual(manager.snapshot("gail", "212647")["run"]["status"], "failed")
        self.assertFalse(manager.busy)
        self.assertIsNone(saved_model(self.db, "gail", "212647"))

    def test_feature_alignment_no_future_discharge_and_fill_semantics(self):
        # A sampled cutoff is hour 77; change values just after it.
        self.db.execute("""
            UPDATE prepared_observations SET value=9999
            WHERE series_id IN ('target','upstream') AND observed_at='2024-01-04 06:00:00'
        """)  # hour 78
        self.db.execute("""
            UPDATE prepared_observations SET value=0, fill_method='zero_fallback'
            WHERE series_id='rain' AND observed_at='2024-01-04 06:00:00'
        """)
        self.db.execute("""
            UPDATE prepared_observations SET value=555, fill_method='linear_interpolation'
            WHERE series_id='temp' AND observed_at='2024-01-04 05:00:00'
        """)
        _, _, rows = self.data({"max_lead_hours": 3})
        index = np.flatnonzero((rows["cutoff_time"] == np.datetime64("2024-01-04T05:00"))
                               & (rows["x"][:, 0] == 1))[0]
        features = dict(zip(rows["feature_columns"], rows["x"][index]))
        self.assertEqual(rows["target"][index], 9999)
        self.assertEqual(rows["target_time"][index], np.datetime64("2024-01-04T06:00"))
        self.assertLess(features["s0_q_lag_0h"], 100)
        self.assertLess(features["s1_q_lag_0h"], 100)
        self.assertTrue(np.isnan(features["s3_temperature_now"]))
        self.assertTrue(np.isnan(features["s2_rain_to_lead"]))
        self.assertEqual(features["s2_rain_fallback_to_lead"], 1)
        self.assertEqual(features["s2_rain_past_24h"], 24)
        self.assertEqual(features["s0_q_lag_71h"],
                         np.float32(10 + 6 * 0.01 + np.sin(6 / 10)))
        self.assertNotIn("cutoff_time", rows["feature_columns"])
        self.assertNotIn("target", rows["feature_columns"])
        self.assertEqual(len(rows["upstream_features"]), 9)

    def test_missing_labels_cutoff_discharge_and_history_are_not_fabricated(self):
        self.db.execute("""
            UPDATE prepared_observations SET value=NULL WHERE series_id='target'
                AND observed_at='2024-01-04 06:00:00'
        """)
        _, _, rows = self.data({"max_lead_hours": 3})
        self.assertFalse(np.any(rows["target_time"] == np.datetime64("2024-01-04T06:00")))
        self.assertFalse(np.any(rows["cutoff_time"] == np.datetime64("2024-01-04T06:00")))
        self.assertGreaterEqual(rows["cutoff_time"].min(), np.datetime64("2024-01-03T23:00"))
        self.assertTrue(np.all(np.isfinite(rows["target"])))

    def test_fit_chronological_split_and_insufficient_history(self):
        summary, _, rows = self.data({"max_lead_hours": 3})
        with self.assertRaisesRegex(ValueError, "Not enough"):
            fit_model(rows, summary)
        with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                   {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
            model, metrics = fit_model(rows, summary, {"min_train_rows": 10, "min_test_rows": 10})
        split = np.datetime64(metrics["split_at"])
        self.assertEqual(metrics["train_rows"], int(np.sum(rows["target_time"] < split)))
        self.assertEqual(metrics["test_rows"], int(np.sum(rows["cutoff_time"] >= split)))
        self.assertEqual(set(metrics["by_lead"]), {"1", "2", "3"})
        self.assertTrue(np.isfinite(metrics["mae"]))
        publish_model(self.db, "gail", "212647", model,
                      {"feature_columns": rows["feature_columns"]}, "roundtrip")
        restored, _ = load_model(self.db, "gail", "212647")
        np.testing.assert_array_equal(model.booster_.predict(rows["x"]), restored.predict(rows["x"]))

    def test_real_training_save_reload_and_failure_preserves_previous_model(self):
        before = self.db.query("SELECT count(*) AS n, sum(value) AS total FROM prepared_observations")
        manager = TrainingManager(self.db)
        manager.start("gail", "212647", "fixture", background=False)
        run = manager.snapshot("gail", "212647")["run"]
        self.assertEqual(run["status"], "success", run["message"])
        self.assertTrue(all(step["status"] == "completed" for step in run["steps"]))
        booster, manifest = load_model(self.db, "gail", "212647")
        self.assertEqual(manifest["preparation_run_id"], "fixture")
        self.assertEqual(manifest["inputs"]["upstream"][0]["station_id"], "212613")
        self.assertEqual(len(manifest["metrics"]["by_lead"]), 60)
        self.assertEqual(self.db.prepared_summary("gail", "hourly"), self.summary)
        self.assertEqual(before, self.db.query(
            "SELECT count(*) AS n, sum(value) AS total FROM prepared_observations"))
        self.assertEqual(booster.feature_name(), manifest["feature_columns"])
        _, _, rows = self.data({"max_lead_hours": 1})
        predicted = booster.predict(rows["x"][:10])
        again, _ = load_model(self.db, "gail", "212647")
        np.testing.assert_array_equal(predicted, again.predict(rows["x"][:10]))
        manifest_path = Path(manifest["model_path"]).parent / "current.json"
        previous = manifest_path.read_bytes()
        with patch("flowmorrow.forecasting.training.os.replace", side_effect=OSError("disk failure")):
            with self.assertRaisesRegex(OSError, "disk failure"):
                publish_model(self.db, "gail", "212647", type("Model", (), {"booster_": booster})(),
                              manifest, "failed")
        self.assertEqual(previous, manifest_path.read_bytes())
        with patch("flowmorrow.forecasting.training.build_rows", side_effect=ValueError("broken features")):
            manager.start("gail", "212647", "fixture", background=False)
        self.assertEqual(manager.snapshot("gail", "212647")["run"]["status"], "failed")
        self.assertEqual(saved_model(self.db, "gail", "212647")["model_file"], manifest["model_file"])
        self.assertFalse(manager.busy)
        old_path = Path(manifest["model_path"])
        unlink = Path.unlink

        def deny_old(path, *args, **kwargs):
            if path == old_path:
                raise PermissionError("file is locked")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", autospec=True, side_effect=deny_old):
            manager.start("gail", "212647", "fixture", background=False)
        run = manager.snapshot("gail", "212647")["run"]
        self.assertEqual(run["status"], "success", run["message"])
        self.assertIn("Cleanup warning", run["message"])
        self.assertIn("file is locked", run["steps"][-1]["message"])
        self.assertTrue(old_path.exists())
        restored, current = load_model(self.db, "gail", "212647")
        self.assertNotEqual(current["model_file"], manifest["model_file"])
        self.assertTrue(np.all(np.isfinite(restored.predict(rows["x"][:10]))))

    def file_model(self):
        model = Mock()
        model.booster_.save_model.side_effect = lambda path: Path(path).write_text(
            "fixture model", encoding="utf-8")
        return model

    def test_successful_publication_removes_only_older_generated_station_models(self):
        model = self.file_model()
        directory = model_directory(self.db, "gail", "212647")
        publish_model(self.db, "gail", "212647", model, {}, "a" * 32)
        old = directory / ("a" * 32 + ".lightgbm.txt")
        orphan = directory / ("c" * 32 + ".lightgbm.txt")
        orphan.write_text("left by an unsuccessful save", encoding="utf-8")
        unrelated = [directory / "notes.txt", directory / "manual.lightgbm.txt"]
        other_station = model_directory(self.db, "gail", "212613")
        other_river = self.db.directory / "models" / "isel" / "hourly" / "212647"
        for parent in (other_station, other_river):
            parent.mkdir(parents=True, exist_ok=True)
            unrelated.append(parent / old.name)
        for path in unrelated:
            path.write_text("keep", encoding="utf-8")
        subdirectory = directory / ("d" * 32 + ".lightgbm.txt")
        subdirectory.mkdir()
        current = publish_model(self.db, "gail", "212647", model, {}, "b" * 32)
        self.assertFalse(old.exists())
        self.assertFalse(orphan.exists())
        self.assertTrue(all(path.read_text(encoding="utf-8") == "keep" for path in unrelated))
        self.assertTrue(subdirectory.is_dir())
        self.assertTrue(Path(current["model_path"]).is_file())
        self.assertEqual(current["cleanup_warnings"], [])
        self.assertEqual(saved_model(self.db, "gail", "212647")["model_file"],
                         "b" * 32 + ".lightgbm.txt")

    def test_failed_save_keeps_previous_model_and_later_success_cleans_orphans(self):
        model = self.file_model()
        directory = model_directory(self.db, "gail", "212647")
        publish_model(self.db, "gail", "212647", model, {}, "a" * 32)
        previous = (directory / "current.json").read_bytes()
        old = directory / ("a" * 32 + ".lightgbm.txt")
        with patch.object(model.booster_, "save_model", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                publish_model(self.db, "gail", "212647", model, {}, "b" * 32)
        self.assertTrue(old.exists())
        self.assertEqual((directory / "current.json").read_bytes(), previous)
        with patch("flowmorrow.forecasting.training.os.replace", side_effect=OSError("publish failed")):
            with self.assertRaisesRegex(OSError, "publish failed"):
                publish_model(self.db, "gail", "212647", model, {}, "c" * 32)
        self.assertTrue(old.exists())
        self.assertEqual((directory / "current.json").read_bytes(), previous)
        self.assertTrue((directory / ("c" * 32 + ".lightgbm.txt")).exists())
        current = publish_model(self.db, "gail", "212647", model, {}, "d" * 32)
        self.assertEqual([path.name for path in directory.glob("*.lightgbm.txt")],
                         [current["model_file"]])

    def test_background_worker_is_single_and_does_not_follow_ui_scope(self):
        manager = TrainingManager(self.db)
        entered, release = Event(), Event()

        def held(*args):
            entered.set()
            release.wait(5)
            raise ValueError("Intentional stop")

        with patch("flowmorrow.forecasting.training.read_snapshot", side_effect=held):
            manager.start("gail", "212647", "fixture")
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(manager.snapshot("isel", None)["busy"])
                self.assertIsNone(manager.snapshot("isel", None)["run"])
                with self.assertRaisesRegex(ValueError, "already training"):
                    manager.start("gail", "212613", "fixture")
                import threading
                worker = next(t for t in threading.enumerate()
                              if t is not threading.current_thread() and t.name.endswith("(_run)"))
            finally:
                release.set()
                worker.join(10)
        self.assertFalse(manager.busy)

    def test_ui_toggle_scope_refresh_start_and_polling(self):
        app = create_app(self.db)
        self.assertIsNotNone(find(app.layout, "training-target"))
        self.assertTrue(find(app.layout, "training-poll").disabled)
        refresh = self.callback(app, "training-context.data")
        context, options, selected, disabled = refresh("gail", "hourly", "model", "training",
                                                       None, 0, None, None)
        self.assertEqual(len(options), 2)
        self.assertFalse(disabled)
        render = self.callback(app, "training-start.disabled")
        rendered = render(context, "212647", "gail", "hourly", None, 0, 0)
        self.assertFalse(rendered[0])
        self.assertTrue(rendered[-2])
        start = self.callback(app, "training-request.data")
        with patch.object(app.flowmorrow_training, "start", return_value="run") as worker:
            request, error = start(1, "gail", "hourly", "212647", context)
            self.assertEqual(error, "")
            self.assertEqual(request["target"], "212647")
            worker.assert_called_once_with("gail", "212647", "fixture", "hourly")
            result = start(1, "isel", "hourly", "212647", context)
            self.assertIs(result[0], no_update)
            self.assertIn("scope changed", result[1])
        daily = refresh("gail", "daily", "model", "training", None, 0, context, "212647")
        self.assertEqual(daily[1], [])
        self.assertIsNone(daily[2])
        self.assertTrue(daily[3])
        self.assertTrue(render(daily[0], None, "gail", "daily", None, 0, 0)[0])
        app.flowmorrow_training.guard.acquire()
        try:
            other = render(None, None, "isel", "hourly", None, 0, 0)
            self.assertTrue(other[0])
            self.assertFalse(other[-2])
            self.assertEqual(other[-1], "true")
        finally:
            app.flowmorrow_training.guard.release()
        self.db.execute("UPDATE prepared_datasets SET run_id='new'")
        refreshed = refresh("gail", "hourly", "model", "training", None, 1, context, "212647")
        self.assertEqual(refreshed[0]["summary"]["run_id"], "new")
        self.db.execute("DELETE FROM prepared_measurements WHERE series_id='target'")
        cleared = refresh("gail", "hourly", "model", "training", None, 2, context, "212647")
        self.assertIsNone(cleared[2])


if __name__ == "__main__":
    unittest.main()

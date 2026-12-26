"""Model retirement is scoped, retryable and independent of measurement cleanup."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings

from flowmorrow.storage.database import Database
from flowmorrow.storage.model_cleanup import MIGRATION, retire_models
from helpers import station, legacy_sources
from test_training import seed_snapshot


class ModelCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = Database(self.root)
        legacy_sources(self.db)
        self.addCleanup(lambda: self.db.close())
        # Model retirement has not run on this simulated existing installation.
        self.db.execute("DELETE FROM app_migrations WHERE id=?", [MIGRATION])

    def write(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture", encoding="utf-8")
        return path

    def reopen(self):
        self.db.close()
        self.db = Database(self.root)

    def test_startup_removes_old_and_configured_models_preserving_all_other_data(self):
        removed = [
            "models/gail/hourly/212647/current.json",
            f"models/gail/hourly/212647/{'a' * 32}.lightgbm.txt",
            f"models/isel/hourly/1/config-{'b' * 24}/current.json",
            f"models/isel/hourly/1/config-{'b' * 24}/{'c' * 32}.json.tmp",
            f"models/isel/hourly/1/config-{'b' * 24}/{'c' * 32}.lightgbm.txt",
        ]
        retained = [
            "models/gail/hourly/212647/personal.txt",
            "models/gail/hourly/212647/custom.lightgbm.txt",
            "models/gail/hourly/212647/config-custom/current.json",
            "models/gail/hourly/custom/current.json",
            "models/other/hourly/1/current.json",
            "catchments/901870010.geojson",
            "hourly/extracted/1-discharge-hourly.csv",
        ]
        for name in removed + retained:
            self.write(name)
        self.db.save_stations([station()])
        self.db.apply_selection(["1"])
        seed_snapshot(self.db, hours=3)
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('future', '1')")
        self.db.execute("INSERT INTO hourly_observations (series_id, observed_at, value) "
                        "VALUES ('future', '2024-01-01', 1)")
        self.db.execute("INSERT INTO weather_forecast_runs VALUES ('gail', now(), now())")
        self.db.execute("INSERT INTO weather_forecast_hours VALUES ('gail', '1', now(), 1, 2)")
        tables = ("stations", "river_stations", "hourly_station_selections", "hourly_series",
                  "hourly_observations", "prepared_datasets", "prepared_measurements",
                  "prepared_observations", "weather_forecast_runs", "weather_forecast_hours")
        def snapshot(name):
            selection = "*"
            if name == "weather_forecast_runs":
                selection = "* REPLACE (CAST(model_run AS VARCHAR) AS model_run, " \
                            "CAST(synced_at AS VARCHAR) AS synced_at)"
            elif name == "weather_forecast_hours":
                selection = "* REPLACE (CAST(valid_at AS VARCHAR) AS valid_at)"
            return self.db.query(f"SELECT {selection} FROM {name}")
        before = {name: snapshot(name) for name in tables}
        self.reopen()
        for name in removed:
            self.assertFalse((self.root / name).exists(), name)
        for name in retained:
            self.assertEqual((self.root / name).read_text(), "fixture", name)
        for name in tables:
            self.assertEqual(snapshot(name), before[name], name)
        self.assertEqual(self.db.query("SELECT * FROM model_cleanup_files"), [])
        self.assertTrue(self.db.query("SELECT completed FROM app_migrations WHERE id=?",
                                      [MIGRATION])[0]["completed"])
        # A future implementation's artifacts must not be deleted on later startups.
        path = self.write(removed[0])
        self.reopen()
        self.assertTrue(path.exists())

    def test_failure_retries_without_clearing_new_measurements_or_reinventorying(self):
        path = self.write("models/gail/hourly/1/current.json")
        unlink = Path.unlink

        def blocked(candidate, *args, **kwargs):
            if candidate == path:
                raise PermissionError("locked")
            return unlink(candidate, *args, **kwargs)

        with patch.object(Path, "unlink", blocked), warnings.catch_warnings(record=True) as caught:
            self.reopen()
        self.assertTrue(any("will retry" in str(row.message) for row in caught))
        self.assertTrue(path.exists())
        future = self.write(f"models/gail/hourly/1/{'d' * 32}.lightgbm.txt")
        legacy_sources(self.db)
        self.db.execute("INSERT INTO hourly_series (id) VALUES ('future')")
        self.reopen()
        self.assertFalse(path.exists())
        self.assertTrue(future.exists())
        self.assertEqual(self.db.query("SELECT id FROM hourly_series"), [{"id": "future"}])

    def test_never_traverses_linked_directories(self):
        path = self.write("models/gail/hourly/1/current.json")
        is_junction = Path.is_junction
        with patch.object(Path, "is_junction",
                          lambda p: p == path.parent or is_junction(p)):
            retire_models(self.db)
        self.assertTrue(path.exists())

    def test_never_deletes_linked_files_or_uses_manifest_paths(self):
        path = self.write("models/gail/hourly/1/current.json")
        outside = self.write("personal/model.txt")
        path.write_text('{"model_path": "' + outside.as_posix() + '"}')
        artifact = self.write(f"models/gail/hourly/1/{'a' * 32}.lightgbm.txt")
        is_symlink = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda p: p == artifact or is_symlink(p)):
            retire_models(self.db)
        self.assertFalse(path.exists())
        self.assertTrue(artifact.exists())
        self.assertEqual(outside.read_text(), "fixture")

    def test_rejects_tampered_pending_paths(self):
        outside = self.write("personal/model.txt")
        self.db.execute("INSERT INTO app_migrations (id) VALUES (?)", [MIGRATION])
        for relative in ("../personal/model.txt", str(outside.absolute()),
                         "models/gail/hourly/1/../../personal/model.txt"):
            self.db.execute("DELETE FROM model_cleanup_files")
            self.db.execute("INSERT INTO model_cleanup_files VALUES (?)", [relative])
            with self.assertRaisesRegex(ValueError, "Invalid model cleanup path"):
                retire_models(self.db)
        self.assertTrue(outside.exists())

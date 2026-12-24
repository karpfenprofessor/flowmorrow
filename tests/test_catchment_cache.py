"""Offline NGP boundary snapshots and provider fallback."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shapely.geometry import Polygon

from flowmorrow.providers.ehyd import EhydClient
from flowmorrow.storage.catchments import load_boundary, save_boundary


class CatchmentCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.geometry = Polygon([(12, 46), (14, 46), (14, 48), (12, 46)])

    def test_roundtrip_is_scoped_by_ngp_id_and_survives_invalid_replacement(self):
        save_boundary(self.temp.name, "gail", self.geometry, "test-source")
        feature = load_boundary(self.temp.name, "gail")
        self.assertEqual(feature["properties"]["basin_id"], "901870010")
        self.assertEqual(feature["geometry"]["coordinates"][0][0], [12, 46])
        self.assertIsNone(load_boundary(self.temp.name, "isel"))
        with self.assertRaises(ValueError):
            save_boundary(self.temp.name, "gail", Polygon(), "test-source")
        self.assertEqual(load_boundary(self.temp.name, "gail"), feature)

    def test_legacy_boundary_is_moved_without_changing_content(self):
        save_boundary(self.temp.name, "gail", self.geometry, "test-source")
        folder = Path(self.temp.name) / "catchments"
        destination = folder / "gail" / "ngp-2021" / "901870010.geojson"
        legacy = folder / "901870010.geojson"
        original = destination.read_bytes()
        destination.rename(legacy)
        self.assertIsNotNone(load_boundary(self.temp.name, "gail"))
        self.assertEqual(destination.read_bytes(), original)
        self.assertFalse(legacy.exists())

    def test_legacy_boundary_does_not_replace_valid_destination(self):
        save_boundary(self.temp.name, "gail", self.geometry, "old")
        folder = Path(self.temp.name) / "catchments"
        destination = folder / "gail" / "ngp-2021" / "901870010.geojson"
        legacy = folder / "901870010.geojson"
        destination.rename(legacy)
        save_boundary(self.temp.name, "gail", self.geometry, "new")
        self.assertEqual(load_boundary(self.temp.name, "gail")["properties"]["source"], "new")
        self.assertFalse(legacy.exists())

    def test_failed_migration_retains_original_and_can_be_retried(self):
        save_boundary(self.temp.name, "gail", self.geometry, "test-source")
        folder = Path(self.temp.name) / "catchments"
        destination = folder / "gail" / "ngp-2021" / "901870010.geojson"
        legacy = folder / "901870010.geojson"
        destination.rename(legacy)
        original = legacy.read_bytes()
        with patch("flowmorrow.storage.catchments.os.replace", side_effect=OSError("disk")):
            with self.assertRaisesRegex(OSError, "disk"):
                load_boundary(self.temp.name, "gail")
        self.assertEqual(legacy.read_bytes(), original)
        self.assertEqual(list(folder.rglob("*.tmp")), [])
        self.assertIsNotNone(load_boundary(self.temp.name, "gail"))
        self.assertEqual(destination.read_bytes(), original)

    def test_fetch_saves_before_station_discovery_and_falls_back_without_overwrite(self):
        client = EhydClient()
        self.addCleanup(client.close)
        client.catchment_directory = self.temp.name
        messages = []
        client.catchment_log = messages.append
        with patch.object(client, "get"), patch(
                "flowmorrow.providers.ehyd.basin_geometry", return_value=self.geometry):
            self.assertTrue(client.catchment("gail").equals(self.geometry))
        original = load_boundary(self.temp.name, "gail")
        with patch.object(client, "get", side_effect=RuntimeError("offline")):
            self.assertTrue(client.catchment("gail").equals(self.geometry))
            with self.assertRaisesRegex(RuntimeError, "offline"):
                client.catchment("isel")
        self.assertEqual(load_boundary(self.temp.name, "gail"), original)
        self.assertIn("last saved", messages[-1])

    def test_corrupt_or_mismatched_cache_is_not_used(self):
        save_boundary(self.temp.name, "gail", self.geometry, "test-source")
        path = Path(self.temp.name) / "catchments" / "gail" / "ngp-2021" / "901870010.geojson"
        feature = json.loads(path.read_text())
        feature["properties"]["basin_id"] = "900540001"
        path.write_text(json.dumps(feature))
        self.assertIsNone(load_boundary(self.temp.name, "gail"))
        path.write_text("invalid json")
        self.assertIsNone(load_boundary(self.temp.name, "gail"))

    def test_failed_atomic_replace_keeps_previous_file_and_cleans_staging(self):
        save_boundary(self.temp.name, "gail", self.geometry, "original")
        previous = load_boundary(self.temp.name, "gail")
        with patch("flowmorrow.storage.catchments.os.replace", side_effect=OSError("disk")):
            with self.assertRaisesRegex(OSError, "disk"):
                save_boundary(self.temp.name, "gail", self.geometry, "replacement")
        self.assertEqual(load_boundary(self.temp.name, "gail"), previous)
        self.assertEqual(list((Path(self.temp.name) / "catchments").rglob("*.tmp")), [])

    def test_map_callbacks_read_cache_even_without_stations(self):
        from flowmorrow.app import create_app
        from flowmorrow.storage.database import Database

        db = Database(self.temp.name)
        self.addCleanup(db.close)
        app = create_app(db)
        save_boundary(self.temp.name, "gail", self.geometry, "test-source")
        callback = app.callback_map["catchment-area-station-map.figure"]["callback"].__wrapped__
        figure = callback([], "gail")
        layers = figure.layout.updatemenus[0].buttons[1].args[0]["map.layers"]
        self.assertEqual(layers[0]["source"]["properties"]["basin_id"], "901870010")
        figure = callback([], "gail", relayout={"map.layers": layers})
        self.assertEqual(figure.layout.updatemenus[0].active, 1)
        self.assertEqual(len(figure.layout.map.layers), 2)
        figure = callback([], "isel")
        self.assertEqual(figure.layout.updatemenus[0].buttons[1].args[0]["map.layers"], [])

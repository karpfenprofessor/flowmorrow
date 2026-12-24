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
        path = Path(self.temp.name) / "catchments" / "901870010.geojson"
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
        self.assertEqual(list((Path(self.temp.name) / "catchments").glob("*.tmp")), [])

    def test_daily_and_hourly_callbacks_read_cache_even_without_stations(self):
        from flowmorrow.app import create_app
        from flowmorrow.storage.database import Database

        db = Database(self.temp.name)
        self.addCleanup(db.close)
        app = create_app(db)
        save_boundary(self.temp.name, "gail", self.geometry, "test-source")
        for key in ("station-map.figure", "hourly-station-map.figure"):
            callback = app.callback_map[key]["callback"].__wrapped__
            args = ([], [], "gail") if key == "station-map.figure" else ([], "gail")
            figure = callback(*args)
            layers = figure.layout.updatemenus[0].buttons[1].args[0]["map.layers"]
            self.assertEqual(layers[0]["source"]["properties"]["basin_id"], "901870010")
            args = ([], [], "isel") if key == "station-map.figure" else ([], "isel")
            figure = callback(*args)
            self.assertEqual(figure.layout.updatemenus[0].buttons[1].args[0]["map.layers"], [])

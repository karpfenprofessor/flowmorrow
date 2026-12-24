"""Offline weather station metadata discovery and selection validation."""

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from shapely.geometry import Polygon

from flowmorrow.providers.geosphere import BASE, GeosphereClient
from flowmorrow.storage.database import Database
from helpers import weather_station


class WeatherDiscoveryTests(unittest.TestCase):
    def test_discovery_includes_inactive_and_missing_activity_but_requires_location(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        stations = [weather_station(i)["metadata"] for i in range(1, 7)]
        stations[1]["is_active"] = False
        del stations[2]["is_active"]
        stations[3]["lon"] = 20
        stations[4]["lon"] = None
        stations[5]["lon"] = 12
        with patch.object(client, "get", return_value=Mock(json=lambda: {"stations": stations})) as get:
            result = client.discover(basin=Polygon([(12, 46), (14, 46), (14, 48), (12, 48)]))
        self.assertEqual([s["id"] for s in result],
                         ["geosphere:1", "geosphere:2", "geosphere:3", "geosphere:6"])
        self.assertFalse(result[1]["metadata"]["is_active"])
        self.assertNotIn("is_active", result[2]["metadata"])
        self.assertTrue(all("closed" not in s for s in result))
        self.assertEqual(client.unavailable_station_ids, [])
        get.assert_called_once_with(BASE + "/metadata")
        self.assertFalse(hasattr(client, "series"))
        self.assertFalse(hasattr(client, "download"))

    def test_combined_and_component_cannot_both_be_selected(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            try:
                db.save_stations([weather_station(1), weather_station(2, group_id=1)])
                with self.assertRaises(ValueError):
                    db.apply_selection(["geosphere:1", "geosphere:2"])
            finally:
                db.close()

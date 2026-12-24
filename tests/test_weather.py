"""Offline weather station metadata discovery and selection validation."""

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from shapely.geometry import Polygon

from flowmorrow.providers.geosphere import BASE, GeosphereClient
from flowmorrow.storage.database import Database
from helpers import weather_station


class WeatherDiscoveryTests(unittest.TestCase):
    def test_discovery_only_requests_metadata_and_excludes_closed_and_outside(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        stations = [weather_station(i)["metadata"] for i in range(1, 4)]
        stations[1]["is_active"] = False
        stations[2]["lon"] = 20
        with patch.object(client, "get", return_value=Mock(json=lambda: {"stations": stations})) as get:
            result = client.discover(basin=Polygon([(12, 46), (14, 46), (14, 48), (12, 48)]))
        self.assertEqual([s["id"] for s in result], ["geosphere:1"])
        self.assertEqual(client.unavailable_station_ids, ["geosphere:2"])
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

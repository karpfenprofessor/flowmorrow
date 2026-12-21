"""Offline tests for the map background and empty initial view."""

import unittest

from flowmorrow.app.views import station_map, station_map_style


class StationMapTests(unittest.TestCase):
    def test_background_uses_opentopomap_with_attribution_and_native_zoom_limit(self):
        style = station_map_style()
        self.assertNotIn("sprite", style)
        source = style["sources"]["opentopomap"]
        self.assertEqual(source["type"], "raster")
        self.assertEqual(source["tiles"], [
            "https://a.tile.opentopomap.org/{z}/{x}/{y}.png",
        ])
        self.assertEqual(source["tileSize"], 256)
        self.assertEqual(source["maxzoom"], 17)
        for credit in ("OpenStreetMap", "SRTM", "OpenTopoMap", "CC-BY-SA"):
            self.assertIn(credit, source["attribution"])
        self.assertEqual(style["layers"], [
            {"id": "opentopomap", "type": "raster", "source": "opentopomap"},
        ])

    def test_empty_map_keeps_background_and_does_not_create_dummy_stations(self):
        figure = station_map([], [])
        self.assertEqual(len(figure.data), 0)
        self.assertEqual(figure.layout.map.style, station_map_style())
        self.assertEqual(figure.layout.clickmode, "none")

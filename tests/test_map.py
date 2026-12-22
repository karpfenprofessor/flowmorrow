"""Offline tests for station map figures."""

import unittest

from flowmorrow.app.views import station_map, station_map_panel, station_map_style
from test_history import station
from test_weather import weather_station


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

    def test_selection_styles_and_draw_order_do_not_depend_on_sync_status(self):
        stations = [
            dict(station("1"), status="failed"),
            dict(station("2"), status="active"),
            dict(weather_station(1), status="synced"),
            dict(weather_station(2), status="active"),
        ]
        before = station_map(stations, [])
        after = station_map(stations, ["1", "geosphere:1"])
        self.assertEqual(sum(len(trace.lat) for trace in before.data), 4)
        self.assertTrue(all(trace.marker.color == "#9ca3af" and trace.marker.size == 10
                            for trace in before.data))
        # All stations share a location. Draw selected markers last so they stay visible.
        markers = [(trace.customdata[0], trace.marker.color, trace.marker.size)
                   for trace in after.data]
        self.assertEqual(sum(len(trace.lat) for trace in after.data), len(stations))
        self.assertEqual(markers, [
            ("2", "#9ca3af", 10), ("geosphere:2", "#9ca3af", 10),
            ("1", "#0072B2", 14), ("geosphere:1", "#9333EA", 14),
        ])
        self.assertTrue(all(trace.marker.symbol == "circle" for trace in after.data))
        self.assertIn("Status: failed", after.data[2].text[0])
        self.assertEqual(after.layout.map, before.layout.map)
        self.assertEqual(after.layout.uirevision, before.layout.uirevision)

    def test_map_legend_explains_the_selection_states(self):
        panel = station_map_panel()
        legend = next(child for child in panel.children
                      if child.to_plotly_json()["props"].get("aria-label") == "Station map legend")
        self.assertEqual([entry.children[1] for entry in legend.children], [
            "Water · selected", "Weather · selected", "Not selected · either type",
        ])

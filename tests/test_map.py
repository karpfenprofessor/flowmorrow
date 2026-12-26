"""Offline tests for station map figures."""

import unittest

from flowmorrow.app.views import station_map, station_map_panel, station_map_style
from helpers import station, weather_station


class StationMapTests(unittest.TestCase):
    def test_in_map_dropdown_adds_boundary_layers_without_changing_station_markers(self):
        boundary = {
            "type": "Feature", "properties": {},
            "geometry": {"type": "Polygon", "coordinates": [
                [[12, 46], [14, 46], [14, 48], [12, 46]],
            ]},
        }
        figure = station_map([dict(station(), status="active")], [], boundary=boundary)
        menu = figure.layout.updatemenus[0]
        self.assertEqual(menu.active, 2)
        self.assertEqual((menu.x, menu.y, menu.xanchor, menu.yanchor),
                         (0.99, 0.99, "right", "top"))
        self.assertEqual(menu.buttons[0].label, "OpenTopoMap")
        self.assertEqual(menu.buttons[1].label, "OpenTopoMap + API Catchment Area")
        self.assertFalse(figure.layout.map.layers)
        layers = menu.buttons[1].args[0]["map.layers"]
        self.assertEqual([layer["type"] for layer in layers], ["fill", "line"])
        self.assertEqual([layer["color"] for layer in layers], ["#ec4899", "#9333ea"])
        self.assertEqual([layer["opacity"] for layer in layers], [0.14, 0.9])
        self.assertTrue(all(layer["source"] == boundary and layer["below"] == "traces"
                            for layer in layers))
        self.assertEqual(len(figure.data), 1)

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
        self.assertEqual(figure.layout.height, 550)
        self.assertEqual(figure.layout.updatemenus[0].active, 2)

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
        self.assertTrue(all(trace.marker.color == "#dc2626" and trace.marker.size == 10
                            for trace in before.data))
        # All stations share a location. Draw selected markers last so they stay visible.
        markers = [(trace.customdata[0], trace.marker.color, trace.marker.size)
                   for trace in after.data]
        self.assertEqual(sum(len(trace.lat) for trace in after.data), len(stations))
        self.assertEqual(markers, [
            ("2", "#dc2626", 10), ("geosphere:2", "#dc2626", 10),
            ("1", "#0072B2", 14), ("geosphere:1", "#9333EA", 14),
        ])
        self.assertTrue(all(trace.marker.symbol == "circle" for trace in after.data))
        self.assertIn("Status: failed", after.data[2].text[0])
        self.assertEqual(after.layout.map, before.layout.map)
        self.assertEqual(after.layout.uirevision, before.layout.uirevision)

    def test_map_description_explains_overlays_and_selection_requirements(self):
        panel = station_map_panel()
        description = panel.children[2].children
        for text in (
            "menu in the upper-right",
            "By default, LamaH B",
            "incremental drainage areas between gauges",
            "dark purple at headwaters to pale lavender downstream",
            "full upstream catchment",
            "these areas can overlap",
            "only loaded basins matched to checked water stations",
            "in the selected river",
            "saved official catchment boundary",
            "OpenTopoMap on its own",
        ):
            with self.subTest(text=text):
                self.assertIn(text, description)

    def test_map_legend_explains_the_selection_states(self):
        panel = station_map_panel()
        self.assertEqual(panel.children[0].children, "Catchment Area Map")
        graph = next(child for child in panel.children if getattr(child, "id", None) == "station-map")
        self.assertEqual(graph.config, {"displayModeBar": False})
        legend = next(child for child in panel.children
                      if child.to_plotly_json()["props"].get("aria-label") == "Station map legend")
        self.assertEqual([entry.children[1] for entry in legend.children], [
            "Water · selected", "Weather · selected",
            "Water · not selected", "Weather · not selected",
        ])
        self.assertEqual([entry.children[0].style["backgroundColor"] for entry in legend.children],
                         ["#0072B2", "#9333EA", "#dc2626", "#dc2626"])

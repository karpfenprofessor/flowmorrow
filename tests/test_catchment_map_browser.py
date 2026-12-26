"""Opt-in offline browser coverage of the catchment map and collapsible catalogues."""

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from shapely.geometry import Polygon

from flowmorrow.app import create_app
from flowmorrow.app.views import station_map
from flowmorrow.storage.catchments import save_boundary
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from test_browser import open_tab
from helpers import FakeClient, weather_station


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class CatchmentMapBrowserTests(unittest.TestCase):
    def test_catchment_dropdown_toggles_saved_boundary_without_toolbar(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        def offline_map(stations, selected, river="gail", **kwargs):
            figure = station_map(stations, selected, river, **kwargs)
            figure.update_layout(map_style="white-bg")
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            # Tiny local LamaH source, with no external data or API requests.
            import shapefile
            from pyproj import CRS
            source = Path(directory) / "lamah-ce"
            attributes = source / "gauges" / "attributes"
            attributes.mkdir(parents=True)
            (attributes / "Gauge_attributes.csv").write_text(
                "ID;govnr;country\n10;1;AUT\n", encoding="utf-8")
            topology = source / "topology"
            topology.mkdir()
            (topology / "Gauge_hierarchy.csv").write_text(
                "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n10;1;0;0\n", encoding="utf-8")
            polygons = source / "incremental" / "polygons"
            polygons.mkdir(parents=True)
            with shapefile.Writer(str(polygons / "Basins_B")) as writer:
                writer.field("ID", "N")
                writer.poly([[(12, 46), (12, 47), (13, 47), (13, 46), (12, 46)]])
                writer.record(10)
            (polygons / "Basins_B.prj").write_text(CRS("EPSG:4326").to_wkt())
            upstream = source / "full-upstream" / "polygons"
            upstream.mkdir(parents=True)
            with shapefile.Writer(str(upstream / "Basins_A")) as writer:
                writer.field("ID", "N")
                writer.poly([[(12, 46), (12, 48), (14, 48), (14, 46), (12, 46)]])
                writer.record(10)
            (upstream / "Basins_A.prj").write_text(CRS("EPSG:4326").to_wkt())
            save_boundary(directory, "gail",
                          Polygon([(12, 46), (14, 46), (14, 48), (12, 46)]), "test")
            manager = DiscoveryManager(db, lambda: FakeClient())
            manager.discover_now("gail")
            db.save_stations([weather_station(9)], "gail", kinds=("weather",))
            app = create_app(db, manager)
            server = make_server("127.0.0.1", 0, app.server, threaded=True)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"),
                        headless=True,
                    )
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    page.route("**/*", lambda route: route.continue_()
                               if route.request.url.startswith("http://127.0.0.1:")
                               else route.abort())
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    graph_id = "catchment-area-station-map"
                    open_tab(page, page.locator("#historical-tabs .tab").filter(
                        has_text="Catchment Area"))
                    graph = page.locator(f"#{graph_id}")
                    expect(graph).to_be_visible()
                    expect(page.get_by_role("heading", name="Catchment Area Map")).to_be_visible()
                    expect(page.get_by_role("heading", name="Catchment Station Discovery")).to_be_visible()
                    for suffix in ("-a", ""):
                        prefix = f"#catchment-area-lamah{suffix}"
                        expect(page.locator(f"{prefix}-log > summary")).to_be_visible()
                        expect(page.locator(f"{prefix}-status")).not_to_be_visible()
                        expect(page.locator(f"{prefix}-matches")).not_to_be_visible()
                        button_box = page.locator(
                            f"#catchment-area-load-lamah{suffix}").bounding_box()
                        log_box = page.locator(f"{prefix}-log").bounding_box()
                        self.assertGreater(log_box["x"], button_box["x"])
                        self.assertAlmostEqual(log_box["y"], button_box["y"], delta=2)
                    reload_panel = page.locator(".catchment-grid > .reload-panel").nth(0)
                    lamah_panel = page.locator(".catchment-grid > .reload-panel").nth(1)
                    self.assertLess(reload_panel.bounding_box()["x"], lamah_panel.bounding_box()["x"])
                    self.assertAlmostEqual(reload_panel.bounding_box()["y"],
                                           lamah_panel.bounding_box()["y"], delta=2)
                    water_panel = page.locator("#catchment-area-water-stations-panel")
                    weather_panel = page.locator("#catchment-area-weather-stations-panel")
                    water_table = page.locator("#catchment-area-water-stations-table")
                    weather_table = page.locator("#catchment-area-weather-stations-table")
                    expect(water_table).not_to_be_visible()
                    expect(weather_table).not_to_be_visible()
                    self.assertLess(graph.bounding_box()["y"], water_panel.bounding_box()["y"])
                    self.assertLess(water_panel.bounding_box()["y"], weather_panel.bounding_box()["y"])
                    water_panel.locator("summary").click()
                    expect(water_table).to_be_visible()
                    expect(weather_table).not_to_be_visible()
                    weather_panel.locator("summary").focus()
                    page.keyboard.press("Enter")
                    expect(weather_table).to_be_visible()
                    expect(water_table).to_be_visible()
                    water_panel.locator("summary").click()
                    expect(water_table).not_to_be_visible()
                    expect(weather_table).to_be_visible()
                    weather_panel.locator("summary").click()
                    expect(weather_table).not_to_be_visible()
                    graph.hover()
                    expect(graph.locator(".modebar")).not_to_be_visible()
                    page.wait_for_function("""id => {
                        const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                        return graph && graph.layout.updatemenus[0].buttons[1].label
                            === 'OpenTopoMap + API Catchment Area';
                    }""", arg=graph_id)
                    graph.locator(".updatemenu-header").click()
                    graph.locator(".updatemenu-dropdown-button").filter(
                        has_text="OpenTopoMap + API Catchment Area").click()
                    page.wait_for_function("""id => {
                        const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                        return graph.layout.map.layers.length === 2
                            && graph._fullLayout.map._subplot.map.getStyle().layers.some(
                                layer => layer.type === 'fill');
                    }""", arg=graph_id)
                    page.get_by_role("button", name="Load LamaH B Basins").click()
                    expect(page.locator("#catchment-area-lamah-matches")).to_contain_text(
                        "LamaH B: 1 matched")
                    expect(page.locator("#catchment-area-lamah-status")).not_to_be_visible()
                    page.locator("#catchment-area-lamah-log > summary").click()
                    expect(page.locator("#catchment-area-lamah-status")).to_be_empty()
                    expect(page.locator("#catchment-area-lamah-matches")).to_contain_text(
                        "eHYD 1")
                    page.locator("#catchment-area-lamah-log > summary").click()
                    expect(page.locator("#catchment-area-lamah-status")).not_to_be_visible()
                    self.assertFalse((Path(directory) / "catchments" / "isel" / "lamah-b").exists())
                    for kind, table, station_name, sid, color in (
                        ("water", water_table, "Station 1", "1", "#0072B2"),
                        ("weather", weather_table, "Weather 9", "geosphere:9", "#9333EA"),
                    ):
                        page.locator(f"#catchment-area-{kind}-stations-panel summary").click()
                        checkbox = table.locator("tr").filter(
                            has_text=station_name).get_by_role("checkbox")
                        expect(checkbox).not_to_be_checked()
                        expect(checkbox).to_be_enabled()
                        checkbox.check()
                        page.wait_for_function("""({id, sid, color}) => {
                            const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                            return graph.data.some(t => t.customdata.includes(sid)
                                && t.marker.color === color) && graph.layout.map.layers.length === 2;
                        }""", arg={"id": graph_id, "sid": sid, "color": color})
                    self.assertEqual(db.selected_station_ids("gail"), ["1", "geosphere:9"])
                    graph.locator(".updatemenu-header").click()
                    graph.locator(".updatemenu-dropdown-button").filter(
                        has_text="LamaH B Basins (selected stations)").click()
                    page.wait_for_function("""id => {
                        const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                        return graph.layout.map.layers[0]?.source.features?.length === 1;
                    }""", arg=graph_id)
                    page.get_by_role("button", name="Load LamaH A Basins").click()
                    expect(page.locator("#catchment-area-lamah-a-matches")).to_contain_text(
                        "LamaH A: 1 matched")
                    expect(page.locator("#catchment-area-lamah-a-status")).not_to_be_visible()
                    page.locator("#catchment-area-lamah-a-log > summary").click()
                    expect(page.locator("#catchment-area-lamah-a-status")).to_be_empty()
                    expect(page.locator("#catchment-area-lamah-a-matches")).to_contain_text(
                        "eHYD 1")
                    page.locator("#catchment-area-lamah-a-log > summary").click()
                    self.assertFalse((Path(directory) / "catchments" / "isel" / "lamah-a").exists())
                    graph.locator(".updatemenu-header").click()
                    graph.locator(".updatemenu-dropdown-button").filter(
                        has_text="LamaH A Basins (selected stations)").click()
                    page.wait_for_function("""id => {
                        const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                        return graph.layout.map.layers[0]?.source.basin_type === 'A'
                            && graph.layout.map.layers[0].source.features.length === 1;
                    }""", arg=graph_id)
                    # Check that a second successful edit also refreshes the map.
                    water_table.locator("tr").filter(
                        has_text="Station 1").get_by_role("checkbox").uncheck()
                    page.wait_for_function("""id => {
                        const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                        return graph.data.some(t => t.customdata.includes('1')
                            && t.marker.color === '#dc2626') && graph.layout.map.layers.length === 2
                            && graph.layout.map.layers[0].source.basin_type === 'A'
                            && graph.layout.map.layers[0].source.features.length === 0;
                    }""", arg=graph_id)
                    open_tab(page, page.locator("#main-tabs .tab").filter(has_text="Model"))
                    open_tab(page, page.locator("#main-tabs .tab").filter(has_text="Historical Measurements"))
                    open_tab(page, page.locator("#historical-tabs .tab").filter(has_text="Catchment Area"))
                    weather_panel.locator("summary").click()
                    expect(weather_table.locator("tr").filter(
                        has_text="Weather 9").get_by_role("checkbox")).to_be_checked()
                    graph.locator(".updatemenu-header").click()
                    graph.locator(".updatemenu-dropdown-button").filter(
                        has_text=re.compile(r"^OpenTopoMap$")).click()
                    page.wait_for_function("""id =>
                        document.querySelector('#' + id + ' .js-plotly-plot')
                            .layout.map.layers.length === 0""", arg=graph_id)
                    page.set_viewport_size({"width": 600, "height": 1000})
                    expect(lamah_panel).to_be_visible()
                    for suffix in ("-a", ""):
                        button_box = page.locator(
                            f"#catchment-area-load-lamah{suffix}").bounding_box()
                        log_box = page.locator(
                            f"#catchment-area-lamah{suffix}-log").bounding_box()
                        self.assertGreater(log_box["y"], button_box["y"])
                        self.assertAlmostEqual(log_box["x"], button_box["x"], delta=2)
                    self.assertGreater(lamah_panel.bounding_box()["y"],
                                       reload_panel.bounding_box()["y"])
                    self.assertAlmostEqual(lamah_panel.bounding_box()["x"],
                                           reload_panel.bounding_box()["x"], delta=2)
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                db.close()

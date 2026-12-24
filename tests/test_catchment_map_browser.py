"""Opt-in offline browser coverage of the catchment map and collapsible catalogues."""

import os
import re
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from shapely.geometry import Polygon

from flowmorrow.app import create_app
from flowmorrow.app.views import station_map
from flowmorrow.storage.catchments import save_boundary
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_browser import open_tab
from test_history import FakeClient
from test_hourly import weather_station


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
            save_boundary(directory, "gail",
                          Polygon([(12, 46), (14, 46), (14, 48), (12, 46)]), "test")
            manager = SyncManager(db, lambda: FakeClient())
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
                    for kind, table, station_name, sid, color in (
                        ("water", water_table, "Station 1", "1", "#0072B2"),
                        ("weather", weather_table, "Weather 9", "geosphere:9", "#9333EA"),
                    ):
                        page.locator(f"#catchment-area-{kind}-stations-panel summary").click()
                        checkbox = table.locator("tr").filter(
                            has_text=station_name).get_by_role("checkbox")
                        expect(checkbox).not_to_be_checked()
                        checkbox.check()
                        page.wait_for_function("""({id, sid, color}) => {
                            const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                            return graph.data.some(t => t.customdata.includes(sid)
                                && t.marker.color === color) && graph.layout.map.layers.length === 2;
                        }""", arg={"id": graph_id, "sid": sid, "color": color})
                    self.assertEqual(db.hourly_enabled_ids("gail"), ["1", "geosphere:9"])
                    self.assertEqual(db.enabled_ids("gail"), [])
                    # Check that a second successful edit also refreshes the map.
                    water_table.locator("tr").filter(
                        has_text="Station 1").get_by_role("checkbox").uncheck()
                    page.wait_for_function("""id => {
                        const graph = document.querySelector('#' + id + ' .js-plotly-plot');
                        return graph.data.some(t => t.customdata.includes('1')
                            && t.marker.color === '#dc2626') && graph.layout.map.layers.length === 2;
                    }""", arg=graph_id)
                    open_tab(page, page.locator("#historical-tabs .tab").filter(has_text="Hourly"))
                    expect(page.locator("#hourly-weather-stations-table tr").filter(
                        has_text="Weather 9").get_by_role("checkbox")).to_be_checked()
                    expect(page.locator("#hourly-water-stations-table tr").filter(
                        has_text="Station 1").get_by_role("checkbox")).not_to_be_checked()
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
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                db.close()

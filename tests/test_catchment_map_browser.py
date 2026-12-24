"""Opt-in browser coverage of the in-map boundary selector, without network data."""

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


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class CatchmentMapBrowserTests(unittest.TestCase):
    def test_daily_and_hourly_dropdown_toggles_saved_boundary(self):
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
                    for label, graph_id in (("Hourly", "hourly-station-map"), ("Daily", "station-map")):
                        open_tab(page, page.locator("#historical-tabs .tab").filter(has_text=label))
                        graph = page.locator(f"#{graph_id}")
                        expect(graph).to_be_visible()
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

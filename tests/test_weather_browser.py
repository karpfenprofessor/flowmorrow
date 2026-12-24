"""Opt-in browser check of both station tables using only offline responses."""

import os
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.app.views import UNSELECTED_MARKER_SIZE, station_map
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_browser import open_tab
from test_weather import FakeWeatherClient


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class WeatherBrowserTests(unittest.TestCase):
    def test_forecast_sync_finishes_for_original_river_after_switch(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server
        from datetime import UTC, datetime

        started, finish = Event(), Event()
        calls = []

        def delayed_sync(database, river):
            calls.append(river)
            started.set()
            finish.wait(timeout=20)
            stamp = datetime(2026, 12, 21, tzinfo=UTC)
            database.replace_weather_forecast(river, stamp, [("geosphere:1", stamp, 2, 4)])

        with TemporaryDirectory() as directory, patch("flowmorrow.app.weather.sync_forecast", delayed_sync):
            db = Database(directory)
            manager = SyncManager(db, FakeWeatherClient)
            app = create_app(db, manager)
            server = make_server("127.0.0.1", 0, app.server, threaded=True)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"))
                    page = browser.new_page()
                    page.route("**/*", lambda route: route.continue_()
                               if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    page.locator("#model-frequency-toggle").click()
                    checkbox = page.locator("#weather-stations-table tr").filter(
                        has_text="Weather 1").get_by_role("checkbox")
                    checkbox.check(timeout=20000)
                    expect(page.locator("#sync-button")).to_be_enabled()
                    page.get_by_text("Forecast", exact=True).click()
                    expect(page.locator("#forecast-cards")).to_contain_text("No saved forecast")
                    self.assertEqual(calls, [])
                    page.locator("#forecast-sync").click()
                    expect(page.locator("#forecast-sync")).to_be_disabled()
                    river = page.locator("#river-selector input")
                    river.fill("Isel")
                    river.press("Enter")
                    expect(page.locator("#forecast-cards")).to_contain_text("Select weather stations")
                    self.assertTrue(started.is_set())
                    finish.set()
                    expect(page.locator("#forecast-action")).to_be_enabled()
                    expect(page.locator("#forecast-freshness")).to_contain_text("No saved forecast")
                    river.fill("Gail")
                    river.press("Enter")
                    expect(page.locator("#forecast-cards .js-plotly-plot")).to_be_visible()
                    plot = page.locator("#forecast-cards .nsewdrag").first
                    for width in (1440, 390):
                        page.set_viewport_size({"width": width, "height": 900})
                        # The graph wrapper can be visible even when the axes
                        # leave only a couple of pixels for bars and lines.
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#forecast-cards .js-plotly-plot');
                            return graph && Math.abs(graph._fullLayout.width - graph.clientWidth) < 1;
                        }""")
                        self.assertGreater(plot.bounding_box()["height"], 100)
                    self.assertEqual(calls, ["gail"])
                    browser.close()
            finally:
                finish.set()
                server.shutdown()
                thread.join(timeout=10)
                db.close()

    def test_weather_and_water_selection_download_chart_and_river_switch(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        def offline_map(stations, selected, river="gail"):
            figure = station_map(stations, selected, river)
            # Exercise the actual OpenTopoMap style without fetching real tiles.
            figure.layout.map.style["sources"]["opentopomap"]["tiles"] = [
                "data:image/png;base64,"
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII="
            ]
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            manager = SyncManager(db, FakeWeatherClient)
            app = create_app(db, manager)
            server = make_server("127.0.0.1", 0, app.server, threaded=True)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"), headless=True)
                    page = browser.new_page(viewport={"width": 1500, "height": 1100})
                    page.route("**/*", lambda route: route.continue_()
                               if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    page.locator("#model-frequency-toggle").click()
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "3 stations discovered", timeout=20000)
                    open_tab(page, page.locator("#historical-tabs .tab").filter(
                        has_text="Catchment Area"))
                    # Check actual rendering as well as Plotly's input data.
                    page.wait_for_function("""markerSize => {
                        const graph = document.querySelector('#catchment-area-station-map .js-plotly-plot');
                        const map = graph?._fullLayout?.map?._subplot?.map;
                        if (!map || !map.loaded()) return false;
                        return map.queryRenderedFeatures().filter(f => f.layer.type === 'circle')
                            .length === 3 && graph.data.every(t => t.marker.symbol === 'circle'
                                && t.marker.color === '#dc2626' && t.marker.size === markerSize);
                    }""", arg=UNSELECTED_MARKER_SIZE)
                    expect(page.get_by_role("list", name="Station map legend")).to_be_visible()
                    open_tab(page, page.locator("#historical-tabs .tab").filter(has_text="Daily"))
                    water = page.locator("#sync-stations-table tr").filter(
                        has_text="Station 1").get_by_role("checkbox")
                    weather = page.locator("#weather-stations-table tr").filter(
                        has_text="Weather 1").get_by_role("checkbox")
                    expect(water).not_to_be_checked()
                    expect(weather).not_to_be_checked()
                    weather.check()
                    # Wait for the saved selection before the shared table refresh can
                    # replace the next checkbox edit.
                    def wait_for_selection(expected):
                        for _ in range(100):
                            if db.enabled_ids() == expected:
                                return
                            page.wait_for_timeout(100)
                        self.assertEqual(db.enabled_ids(), expected)

                    wait_for_selection(["geosphere:1"])
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    water.check()
                    expect(page.locator("#selection-status")).to_be_empty()
                    wait_for_selection(["1", "geosphere:1"])
                    self.assertEqual(db.enabled_ids(), ["1", "geosphere:1"])
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-status")).to_contain_text(
                        "2 stations; 2 series imported; 0 failures", timeout=20000)
                    expect(page.locator("#weather-stations-table")).to_contain_text("2024-01-03")
                    water.uncheck()
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    wait_for_selection(["geosphere:1"])
                    self.assertEqual(db.enabled_ids(), ["geosphere:1"])
                    field = page.locator("#parameter-selector input")
                    field.fill("Daily precipitation")
                    field.press("Enter")
                    start = page.get_by_role("textbox", name="Start Date", exact=True)
                    end = page.get_by_role("textbox", name="End Date", exact=True)
                    end.fill("2024-01-03")
                    end.press("Enter")
                    start.fill("2024-01-01")
                    start.press("Enter")
                    page.wait_for_function("""() => {
                        const graph = document.querySelector('#discharge-chart .js-plotly-plot');
                        return graph.layout.yaxis.title.text === 'mm' && graph.data.length === 1
                            && graph.data[0].y[0] === 0;
                    }""")
                    page.locator("#sync-history-panel > summary").click()
                    expect(page.locator("#sync-history")).to_contain_text("2 series imported")
                    page.reload()
                    page.locator("#model-frequency-toggle").click()
                    expect(weather).to_be_checked(timeout=20000)
                    expect(water).not_to_be_checked()
                    river = page.locator("#river-selector input")
                    river.fill("Isel")
                    river.press("Enter")
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "3 stations discovered", timeout=20000)
                    expect(weather).not_to_be_checked(timeout=20000)
                    expect(page.locator("#sync-button")).to_be_disabled(timeout=10000)
                    self.assertEqual(db.enabled_ids("gail"), ["geosphere:1"])
                    self.assertEqual(db.enabled_ids("isel"), [])
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=10)
                if manager.guard.acquire(timeout=10):
                    manager.guard.release()
                db.close()

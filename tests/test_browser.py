"""Opt-in navigation check with local data and no external network."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from helpers import station


def open_tab(page, tab):
    """Wait for active draws before Dash unmounts the outgoing tab's graphs."""
    page.wait_for_function("""() =>
        !document.querySelector('[data-dash-is-loading="true"]') &&
        [...document.querySelectorAll('.js-plotly-plot')].every(
            graph => graph._fullLayout && !graph._drawing
                && !graph.classList.contains('dash-graph--pending'))
    """)
    tab.click()


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class NavigationBrowserTests(unittest.TestCase):
    def test_chart_viewer_linked_zoom_legend_and_navigation(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            db.save_stations([station("1")])
            db.apply_selection(["1"])
            db.execute("INSERT INTO lamah_gauges VALUES (10, '1')")
            for hour in range(24):
                stamp = f"2000-01-01 {hour:02}:00:00"
                db.execute("INSERT INTO lamah_discharge_hourly (gauge_id, observed_at, qobs) "
                           "VALUES (10, ?, ?)", [stamp, hour + 1])
                db.execute("INSERT INTO lamah_b_weather_hourly (gauge_id, observed_at, prec) "
                           "VALUES (10, ?, ?)", [stamp, hour / 10])
            manager = DiscoveryManager(db)
            with (patch.object(manager, "start_discovery", return_value=False),
                  patch("flowmorrow.app.views.station_map_style", return_value="white-bg")):
                app = create_app(db, manager)
                server = make_server("127.0.0.1", 0, app.server, threaded=True)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(
                            channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"), headless=True)
                        page = browser.new_page()
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        expect(page.locator("#historical-tabs .tab")).to_have_count(2)
                        expect(page.locator("#catchment-area-station-map")).to_be_visible()
                        open_tab(page, page.locator("#historical-tabs .tab").filter(has_text="Chart Viewer"))
                        expect(page.locator("#chart-viewer-chart")).to_be_visible()
                        expect(page.locator("#catchment-area-station-map")).to_have_count(0)
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#chart-viewer-chart .js-plotly-plot');
                            return g && g.data && g.data.length === 2 && g.data[0].x.length === 24
                                && !g._drawing &&
                                !document.querySelector('[data-dash-is-loading="true"]');
                        }""")
                        box = page.locator("#chart-viewer-chart .xy .nsewdrag").bounding_box()
                        page.mouse.move(box["x"] + box["width"] * 0.2,
                                        box["y"] + box["height"] * 0.2)
                        page.mouse.down()
                        page.mouse.move(box["x"] + box["width"] * 0.6,
                                        box["y"] + box["height"] * 0.8, steps=10)
                        page.mouse.up()
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#chart-viewer-chart .js-plotly-plot');
                            const a = g._fullLayout.xaxis.range.map(Date.parse);
                            const b = g._fullLayout.xaxis2.range.map(Date.parse);
                            return a.every((value, i) => value === b[i]) &&
                                a[1] - a[0] < 12 * 3600000;
                        }""")
                        page.locator("#chart-viewer-chart .legendtoggle").click()
                        page.wait_for_function("""() =>
                            document.querySelector('#chart-viewer-chart .js-plotly-plot')
                                .data.every(t => t.visible === 'legendonly')
                        """)
                        open_tab(page, page.locator("#historical-tabs .tab").filter(has_text="Catchment Area"))
                        expect(page.locator("#model-frequency-toggle")).to_have_count(0)
                        expect(page.locator("#catchment-area-station-map")).to_be_visible()
                        open_tab(page, page.locator("#main-tabs .tab").filter(has_text="Model"))
                        expect(page.locator("#model-tabs .tab")).to_have_count(3)
                        expect(page.locator("#preparation-start")).to_be_visible()
                        for label in ("Training", "Evaluation"):
                            open_tab(page, page.locator("#model-tabs .tab").filter(has_text=label))
                            expect(page.locator(f"#model-{label.lower()}-placeholder")).to_be_visible()
                        expect(page.locator("#training-start")).to_have_count(0)
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)
                    db.close()

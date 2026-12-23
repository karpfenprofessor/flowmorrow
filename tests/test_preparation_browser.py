"""Opt-in browser coverage of the prepared chart, using only local fixture data."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import plotly.graph_objects as go

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_history import series, station
from test_weather import weather_station


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class PreparationBrowserTests(unittest.TestCase):
    def test_multi_axis_chart_refresh_and_river_switch(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            self.addCleanup(db.close)
            db.save_stations([station("1"), weather_station(1), weather_station(2)], "gail")
            daily = series("1")
            level = {**daily, "id": "level", "parameter": "water_level", "unit": "cm"}
            db.save_series("1", [daily, level])
            for index in (1, 2):
                db.save_series(f"geosphere:{index}", [{
                    **daily, "id": f"rain-{index}", "station_id": f"geosphere:{index}",
                    "parameter": "precipitation", "unit": "mm",
                }])
            db.apply_selection(["1", "geosphere:1", "geosphere:2"], "gail")
            db.apply_hourly_selection(["1"], "gail")
            db.execute("""
                INSERT INTO hourly_series (id, station_id, parameter, unit, time_basis)
                VALUES ('hourly-q', '1', 'discharge', 'm³/s', 'UTC');
                INSERT INTO hourly_observations (series_id, observed_at, value) VALUES
                    ('hourly-q', '2024-01-03 00:00:00', 1),
                    ('hourly-q', '2024-01-03 02:00:00', 3);
            """)
            for sid, values in ((daily["id"], (0, None, 5)), ("level", (10, 20, 30)),
                                ("rain-1", (1, 2, 3)), ("rain-2", (4, 5, 6))):
                for day, value in enumerate(values, 1):
                    db.execute("INSERT INTO observations (series_id, day, value) VALUES (?, ?, ?)",
                               [sid, f"2024-01-{day:02}", value])
            manager = SyncManager(db)
            with (patch.object(manager, "start_discovery", return_value=None),
                  patch("flowmorrow.app.station_map", return_value=go.Figure())):
                app = create_app(db, manager)
                # Persist after startup: the viewer must not rely on its empty startup cache.
                db.prepare_measurements([daily["id"], "level", "rain-1", "rain-2"])
                server = make_server("127.0.0.1", 0, app.server, threaded=True)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(
                            channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"),
                            headless=True)
                        page = browser.new_page(viewport={"width": 1500, "height": 1100})
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:")
                                   else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        page.locator("#model-frequency-toggle").click()
                        page.get_by_text("Model", exact=True).click()
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "4 measurements", timeout=20000)

                        def choose(side, label):
                            field = page.locator(f"#preparation-chart-{side} input")
                            field.fill(label)
                            page.locator(".VirtualizedSelectOption").filter(has_text=label).click()
                            field.press("Tab")

                        choose("right", "Station 1")
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 2 && graph.data.every(t => t.yaxis === 'y2');
                        }""")
                        choose("left", "Weather 1")
                        choose("left", "Weather 2")
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 4
                                && graph.data.filter(t => t.yaxis === 'y').length === 2
                                && graph.data.some(t => t.y.includes(null));
                        }""")
                        dates = page.locator("#preparation-chart-dates input")
                        dates.nth(0).fill("2024-01-02")
                        dates.nth(0).press("Tab")
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 4 && graph.data.every(t => t.x.length === 2);
                        }""")
                        page.locator("#preparation-chart-reset-dates").click()
                        expect(dates.nth(0)).to_have_value("2024-01-01")
                        expect(dates.nth(1)).to_have_value("2024-01-03")
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 4 && graph.data.every(t => t.x.length === 3);
                        }""")
                        # Reset must also clear interactive zoom when picker dates are unchanged.
                        page.evaluate("""async () => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            await Plotly.relayout(graph, {
                                'xaxis.range': ['2024-01-02', '2024-01-03'],
                                'yaxis.range': [1.5, 2.5],
                                'yaxis.autorange': false
                            });
                        }""")
                        page.locator("#preparation-chart-reset-dates").click()
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.layout.xaxis.range[0].startsWith('2024-01-01')
                                && graph.layout.yaxis.autorange !== false
                                && graph.data.length === 4;
                        }""")
                        picker_box = page.locator("#preparation-chart-dates").bounding_box()
                        button_box = page.locator("#preparation-chart-reset-dates").bounding_box()
                        self.assertGreaterEqual(
                            button_box["x"] - (picker_box["x"] + picker_box["width"]), 12)
                        # Re-enter the tab with persisted chart context, then reload the browser.
                        page.get_by_text("Historical Measurements", exact=True).click()
                        page.get_by_text("Model", exact=True).click()
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "4 measurements", timeout=20000)
                        page.reload()
                        page.locator("#model-frequency-toggle").click()
                        page.get_by_text("Model", exact=True).click()
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "4 measurements", timeout=20000)
                        choose("right", "Station 1")
                        # Exercise the real preparation button and final polling refresh.
                        table = page.locator("#preparation-measurements")
                        table.locator("tr").filter(has_text="Daily mean water level").get_by_role(
                            "checkbox").check()
                        page.locator("#preparation-start").click()
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "1 measurements", timeout=20000)
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 1
                                 && graph.data.every(t => t.name.includes('water level'));
                         }""")
                        # The toggle switches the actual input table and saved snapshot.
                        page.locator("#model-frequency-toggle").click()
                        expect(table).to_contain_text("hourly")
                        expect(table).not_to_contain_text("Daily mean water level")
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "No prepared dataset")
                        table.get_by_role("checkbox").last.check()
                        page.locator("#preparation-start").click()
                        expect(page.locator("#preparation-result")).to_contain_text("Hourly")
                        expect(page.locator("#preparation-run-status")).to_have_text(
                            "Complete", timeout=20000)
                        choose("right", "Station 1")
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 1 && graph.data[0].x.length === 3
                                && graph.data[0].y[1] === null
                                && graph.data[0].hovertemplate.includes('%H:%M')
                                && graph.layout.xaxis.title.text.includes('UTC');
                        }""")
                        self.assertEqual(db.prepared_summary()["row_count"], 3)
                        self.assertEqual(db.prepared_summary("gail", "hourly")["row_count"], 3)
                        page.locator("#model-frequency-toggle").click()
                        expect(table).to_contain_text("Daily mean water level")
                        expect(page.locator("#preparation-result")).to_contain_text("Daily")
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "1 measurements")
                        river = page.locator("#river-selector input")
                        river.fill("Isel")
                        river.press("Enter")
                        expect(page.locator("#preparation-chart-coverage")).to_contain_text(
                            "No prepared dataset", timeout=20000)
                        page.wait_for_function("""() => document.querySelector(
                            '#preparation-chart .js-plotly-plot')?.data.length === 0""")
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)

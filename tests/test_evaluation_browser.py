"""Opt-in real Plotly click/zoom and river-scope checks, with no external requests."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import plotly.graph_objects as go

from helpers import model_component_app as create_app, fixture_drainage
from flowmorrow.forecasting.training import TrainingManager
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from test_training import seed_snapshot


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class EvaluationBrowserTests(unittest.TestCase):
    def setUp(self):
        fixture_drainage(self)

    def test_discharge_click_preserves_zoom_and_switching_rivers_clears_replay(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            self.addCleanup(db.close)
            seed_snapshot(db, hours=2400)
            for old, new in [
                ("target", "212647:discharge:hourly"),
                ("upstream", "212613:discharge:hourly"),
                ("rain", "geosphere:1:klima-v2-1h:rr"),
                ("temp", "geosphere:1:klima-v2-1h:tl"),
            ]:
                for table in ("prepared_measurements", "prepared_observations"):
                    db.execute(f"UPDATE {table} SET series_id=? WHERE series_id=?", [new, old])
            with patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                       {"n_estimators": 3, "n_jobs": 1, "verbosity": -1}):
                TrainingManager(db).start("gail", "212647", "fixture", background=False,
                                          selected_series=[])
                TrainingManager(db).start("gail", "212647", "fixture", background=False)
                TrainingManager(db).start("gail", "212613", "fixture", background=False)
            sync = DiscoveryManager(db)
            with (patch.object(sync, "start_discovery", return_value=None),
                  patch("flowmorrow.app.station_map", return_value=go.Figure())):
                app = create_app(db, sync)
                server = make_server("127.0.0.1", 0, app.server, threaded=True)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(
                            channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"), headless=True)
                        page = browser.new_page(viewport={"width": 1440, "height": 1100})
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        page.get_by_text("Model", exact=True).click()
                        page.get_by_text("Evaluation", exact=True).click()
                        expect(page.locator("#evaluation-model-status")).to_contain_text("fixture")
                        field = page.locator("#evaluation-target input")
                        field.fill("Mauthen")
                        page.locator(".VirtualizedSelectOption").filter(has_text="Mauthen").click()
                        field.press("Tab")
                        graph = page.locator("#evaluation-chart .js-plotly-plot")
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#evaluation-chart .js-plotly-plot');
                            return g && g.data[0]?.name.includes('Mauthen');
                        }""")
                        expect(graph.locator(".scatterlayer .trace").first.locator(".point")).to_have_count(240)
                        self.assertEqual(graph.evaluate("g => g.data.map(t => t.visible)"),
                                         [True, True, None, "legendonly"])
                        expect(page.locator("#evaluation-previous")).to_be_disabled()
                        expect(page.locator("#evaluation-next")).to_be_enabled()
                        # Exercise actual Plotly drag zoom, not a programmatic relayout.
                        graph.scroll_into_view_if_needed()
                        box = graph.locator(".nsewdrag").first.bounding_box()
                        page.mouse.move(box["x"] + box["width"] * 0.1, box["y"] + 3)
                        page.mouse.down()
                        page.mouse.move(box["x"] + box["width"] * 0.65,
                                        box["y"] + box["height"] - 3, steps=12)
                        page.mouse.up()
                        zoom = graph.evaluate("g => g.layout.xaxis.range")
                        point = graph.locator(".scatterlayer .trace").first.locator(".point").nth(100)
                        # Do not let the drag mouse-up and click count as a reset double-click.
                        point.click(force=True, delay=400)
                        expect(page.locator("#evaluation-replay-status")).to_contain_text(
                            "60 hourly discharge predictions", timeout=15000)
                        self.assertEqual(graph.evaluate("g => g.data.length"), 6)
                        self.assertEqual(graph.evaluate("g => g.layout.xaxis.range"), zoom)
                        # The model selector changes replay inputs without changing station.
                        model_field = page.locator("#evaluation-model input")
                        model_field.fill("Target discharge only")
                        page.locator(".VirtualizedSelectOption").filter(
                            has_text="Target discharge only").click()
                        model_field.press("Tab")
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#evaluation-chart .js-plotly-plot');
                            return g.data.length === 1;
                        }""")
                        expect(page.locator("#evaluation-replay-status")).to_contain_text(
                            "Click a discharge point")
                        model_field.fill("air_temperature")
                        page.locator(".VirtualizedSelectOption").filter(
                            has_text="air_temperature").click()
                        model_field.press("Tab")
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#evaluation-chart .js-plotly-plot');
                            return g.data.length === 4;
                        }""")
                        # Changing targets must refresh even when the date range is unchanged.
                        field = page.locator("#evaluation-target input")
                        field.fill("Maria")
                        page.locator(".VirtualizedSelectOption").filter(has_text="Maria").click()
                        field.press("Tab")
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#evaluation-chart .js-plotly-plot');
                            return g.data.length === 4 && g.data[0].name.includes('Maria');
                        }""")
                        self.assertEqual(graph.evaluate("g => g.data[3].visible"), "legendonly")
                        self.assertIn("downstream reference", graph.evaluate("g => g.data[3].name"))
                        self.assertEqual(page.locator("#evaluation-dates input").first.input_value(), "2024-01-01")
                        self.assertEqual(page.locator("#evaluation-dates input").nth(1).input_value(), "2024-01-10")
                        page.locator("#evaluation-next").click()
                        expect(page.locator("#evaluation-dates input").first).to_have_value("2024-01-11")
                        expect(page.locator("#evaluation-dates input").nth(1)).to_have_value("2024-01-20")
                        page.wait_for_function("""() => {
                            const g = document.querySelector('#evaluation-chart .js-plotly-plot');
                            return g.layout.xaxis.range[0].startsWith('2024-01-11');
                        }""")
                        page.locator("#evaluation-previous").click()
                        expect(page.locator("#evaluation-dates input").first).to_have_value("2024-01-01")
                        expect(page.locator("#evaluation-dates input").nth(1)).to_have_value("2024-01-10")
                        # Provider series IDs contain colons; unmounting must still clean up the graph.
                        page.get_by_text("Forecast", exact=True).click()
                        expect(page.locator("#main-tabs .tab--selected")).to_have_text("Forecast")
                        expect(page.locator("#forecast-tabs")).to_be_visible()
                        page.get_by_text("Model", exact=True).click()
                        expect(page.locator("#evaluation-model-status")).to_contain_text("fixture")
                        page.get_by_text("Evaluation", exact=True).click()
                        expect(page.locator("#evaluation-chart .js-plotly-plot")).to_be_visible()
                        field = page.locator("#river-selector input")
                        field.fill("Isel")
                        page.locator(".VirtualizedSelectOption").filter(has_text="Isel").click()
                        field.press("Tab")
                        expect(page.locator("#evaluation-model-status")).to_contain_text(
                            "Train an hourly model")
                        page.wait_for_function(
                            "document.querySelector('#evaluation-chart .js-plotly-plot').data.length === 0")
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(10)


if __name__ == "__main__":
    unittest.main()

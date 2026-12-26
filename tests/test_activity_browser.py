"""Opt-in browser checks; all provider and external network access is disabled."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class ActivityBrowserTests(unittest.TestCase):
    def test_requests_background_work_layout_and_reduced_motion(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            manager = DiscoveryManager(db)
            with patch.object(manager, "start_discovery", return_value=False):
                app = create_app(db, manager)
                server = make_server("127.0.0.1", 0, app.server, threaded=True)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(
                            channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"),
                            headless=True)
                        page = browser.new_page(viewport={"width": 1500, "height": 1000})
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:")
                                   else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        indicator = page.locator("#global-activity")
                        expect(page.locator("#catchment-area-discovery-log-panel")).to_be_hidden()
                        expect(indicator).to_have_attribute("data-active", "false")
                        self.assertEqual(page.title(), "flowmorrow")
                        expect(page.locator("h1")).to_contain_text("flowmorrow")
                        icon = indicator.locator(".activity-icon")
                        self.assertEqual(icon.evaluate(
                            "el => getComputedStyle(el, '::after').animationName"), "none")
                        curve_response = page.request.get(
                            f"http://127.0.0.1:{server.server_port}/assets/curve.svg")
                        self.assertTrue(curve_response.ok)
                        self.assertIn("<path", curve_response.text())

                        # No callback requests at all while the application is idle.
                        requests = []
                        page.on("request", lambda request: requests.append(request.post_data_json)
                                if "/_dash-update-component" in request.url else None)
                        # Network idle can precede Plotly's first render and its
                        # chained callbacks, especially on a cold browser cache.
                        expect(page.locator(
                            "#catchment-area-station-map .js-plotly-plot")).to_be_visible(timeout=20000)
                        page.wait_for_load_state("networkidle")
                        requests.clear()
                        page.wait_for_timeout(4500)
                        self.assertEqual(requests, [])

                        # Hold two real fetches to verify overlap and error cleanup.
                        held = []

                        def callbacks(route):
                            if route.request.post_data_json.get("changedPropIds") == ["activity-test"]:
                                held.append(route)
                            else:
                                route.continue_()

                        page.route("**/_dash-update-component", callbacks)
                        page.evaluate("""() => {
                            for (let i = 0; i < 2; i++) {
                                fetch('/_dash-update-component', {
                                    method: 'POST',
                                    body: JSON.stringify({changedPropIds: ['activity-test']})
                                }).catch(() => {});
                            }
                        }""")
                        expect(indicator).to_have_attribute("data-active", "true")
                        self.assertEqual(len(held), 2)
                        held[0].fulfill(status=200, body="{}")
                        expect(indicator).to_have_attribute("data-active", "true")
                        held[1].abort()
                        expect(indicator).to_have_attribute("data-active", "false")

                        # The global guard also covers workers on a different river.
                        manager.guard.acquire()
                        try:
                            # A user action discovers the active worker and enables polling.
                            field = page.locator("#river-selector input")
                            field.fill("Isel")
                            field.press("Enter")
                            expect(indicator).to_have_attribute("data-busy", "true", timeout=10000)
                            expect(indicator).to_have_attribute("data-active", "true")
                            expect(page.locator("#activity-label")).to_have_text("Loading")
                            self.assertEqual(icon.evaluate(
                                "el => getComputedStyle(el, '::after').animationName"), "activity-draw")
                            first_clip = icon.evaluate(
                                "el => getComputedStyle(el, '::after').clipPath")
                            page.wait_for_timeout(250)
                            self.assertNotEqual(first_clip, icon.evaluate(
                                "el => getComputedStyle(el, '::after').clipPath"))
                            page.emulate_media(reduced_motion="reduce")
                            self.assertEqual(icon.evaluate(
                                "el => getComputedStyle(el, '::after').animationName"), "none")
                            self.assertEqual(icon.evaluate(
                                "el => getComputedStyle(el, '::after').clipPath"), "none")
                        finally:
                            manager.guard.release()
                        expect(indicator).to_have_attribute("data-active", "false", timeout=10000)
                        expect(page.locator("#activity-label")).to_have_text("Idle")
                        page.emulate_media(reduced_motion="no-preference")
                        self.assertEqual(icon.evaluate(
                            "el => getComputedStyle(el, '::after').animationName"), "none")
                        page.wait_for_load_state("networkidle")
                        requests.clear()
                        page.wait_for_timeout(4500)
                        self.assertEqual(requests, [])
                        for width in (1500, 900, 390):
                            page.set_viewport_size({"width": width, "height": 1000})
                            box = indicator.bounding_box()
                            self.assertAlmostEqual(box["x"] + box["width"] / 2, width / 2, delta=1)
                            for selector in (".app-name", ".river-selector"):
                                other = page.locator(selector).bounding_box()
                                self.assertTrue(
                                    box["x"] + box["width"] <= other["x"]
                                    or other["x"] + other["width"] <= box["x"]
                                    or box["y"] + box["height"] <= other["y"]
                                    or other["y"] + other["height"] <= box["y"])
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)
                    db.close()

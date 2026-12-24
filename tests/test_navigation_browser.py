"""Opt-in navigation interaction checks with all external requests blocked."""

import os
import re
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_browser import open_tab


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class NavigationBrowserTests(unittest.TestCase):
    def test_model_frequency_toggle_position_keyboard_and_historical_default(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            manager = SyncManager(db)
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
                        page = browser.new_page()
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:")
                                   else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        toggle = page.get_by_role(
                            "switch", name=re.compile(r"^Hourly frequency for model preparation"))
                        model = page.locator("#main-tabs .tab").filter(has_text="Model")
                        historical = page.locator("#main-tabs .tab").filter(
                            has_text="Historical Measurements")
                        for width in (1440, 850, 390):
                            page.set_viewport_size({"width": width, "height": 900})
                            expect(toggle).to_have_attribute("aria-checked", "true")
                            expect(page.locator("#historical-tabs .model-subtab--selected")).to_have_text(
                                "Catchment Area")
                            expect(page.locator("#catchment-area-station-map")).to_be_visible()
                            # Wait for the ResizeObserver to update sticky dimensions.
                            page.wait_for_function("""() => {
                                const t = document.querySelector('#model-frequency-toggle')
                                    .getBoundingClientRect();
                                const m = document.querySelectorAll('#main-tabs .tab')[1]
                                    .getBoundingClientRect();
                                return t.x >= m.x && t.right <= m.right &&
                                    t.y >= m.y && t.bottom <= m.bottom;
                            }""")
                            bounds = model.bounding_box()
                            label = model.locator("span").first.bounding_box()
                            self.assertAlmostEqual(label["x"] + label["width"] / 2,
                                                   bounds["x"] + bounds["width"] / 2, delta=1)
                            toggle.click()
                            expect(toggle).to_have_attribute("aria-checked", "false")
                            expect(historical).to_have_class(re.compile(r"\btab--selected\b"))
                            expect(page.locator("#historical-tabs .model-subtab--selected")).to_have_text("Daily")
                            toggle.click()
                            expect(page.locator("#historical-tabs .model-subtab--selected")).to_have_text("Hourly")
                            toggle.click()
                            expect(page.locator("#historical-tabs .model-subtab--selected")).to_have_text("Daily")
                            model.click()
                            expect(page.locator("#model-tabs")).to_be_visible()
                            toggle.focus()
                            toggle.press("Space")
                            expect(toggle).to_have_attribute("aria-checked", "true")
                            expect(page.locator("#model-tabs")).to_be_visible()
                            open_tab(page, historical)
                            expect(page.locator("#historical-tabs .model-subtab--selected")).to_have_text(
                                "Catchment Area")
                            open_tab(page, page.locator("#historical-tabs .tab").filter(has_text="Daily"))
                            expect(toggle).to_have_attribute("aria-checked", "true")
                            model.click()
                            open_tab(page, historical)
                            expect(page.locator("#historical-tabs .model-subtab--selected")).to_have_text(
                                "Catchment Area")
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=5)
                    db.close()

"""Opt-in navigation check with local data and no external network."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager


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
    def test_catchment_is_the_only_historical_tab_and_model_has_no_frequency_toggle(self):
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
                            channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"), headless=True)
                        page = browser.new_page()
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        expect(page.locator("#historical-tabs .tab")).to_have_count(1)
                        expect(page.locator("#catchment-area-station-map")).to_be_visible()
                        expect(page.locator("#model-frequency-toggle")).to_have_count(0)
                        expect(page.locator("#catchment-area-station-map")).to_be_visible()
                        open_tab(page, page.locator("#main-tabs .tab").filter(has_text="Model"))
                        expect(page.locator("#model-tabs .tab")).to_have_count(3)
                        for label in ("Preparation", "Training", "Evaluation"):
                            open_tab(page, page.locator("#model-tabs .tab").filter(has_text=label))
                            expect(page.locator(f"#model-{label.lower()}-placeholder")).to_be_visible()
                        expect(page.locator("#training-start")).to_have_count(0)
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)
                    db.close()

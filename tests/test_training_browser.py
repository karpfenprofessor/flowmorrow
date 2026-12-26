"""Opt-in rendered training workflow with local prepared fixtures, never live APIs."""

import os
import re
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

import plotly.graph_objects as go

from helpers import lamah_training_fixture
from flowmorrow.app import create_app
from flowmorrow.forecasting.training import build_rows, saved_model
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class TrainingBrowserTests(unittest.TestCase):
    def test_select_train_switch_rivers_and_show_saved_model_without_frequency_toggle(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            self.addCleanup(db.close)
            lamah_training_fixture(db)
            sync = DiscoveryManager(db)
            entered, release = Event(), Event()

            def held_features(*args, **kwargs):
                entered.set()
                if not release.wait(30):
                    raise ValueError("Test did not release the feature builder.")
                return build_rows(*args, **kwargs)

            with (patch.object(sync, "start_discovery", return_value=None),
                  patch("flowmorrow.app.station_map", return_value=go.Figure()),
                  patch("flowmorrow.forecasting.training.build_rows", side_effect=held_features),
                  patch("flowmorrow.forecasting.training.MODEL_PARAMETERS",
                        {"n_estimators": 3, "n_jobs": 1, "verbosity": -1})):
                app = create_app(db, sync)
                server = make_server("127.0.0.1", 0, app.server, threaded=True)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(
                            channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"), headless=True)
                        page = browser.new_page(viewport={"width": 1440, "height": 1000})
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        page.get_by_text("Model", exact=True).click()
                        page.locator("#model-tabs .tab").filter(has_text="Training").click()

                        def choose(selector, text):
                            field = page.locator(f"#{selector} input")
                            field.fill(text)
                            page.locator(".VirtualizedSelectOption").filter(has_text=text).click()
                            field.press("Tab")

                        expect(page.locator("#training-input-summary")).to_contain_text("Station 2")
                        expect(page.locator("#training-target .Select")).to_have_class(
                            re.compile(".*is-disabled.*"))
                        expect(page.locator("#training-measurements input:checked")).to_have_count(4)
                        temperature = page.locator("#training-measurements label").filter(
                            has_text="2m_temp").locator("input")
                        temperature.uncheck()
                        expect(page.locator("#training-measurements input:checked")).to_have_count(3)
                        expect(page.locator("#training-input-summary")).not_to_contain_text("2m_temp")
                        temperature.check()
                        expect(page.locator("#training-start")).to_be_enabled()
                        expect(page.locator("#model-frequency-toggle")).to_have_count(0)
                        expect(page.locator("#training-start")).to_be_enabled()
                        page.locator("#training-start").click()
                        expect(page.locator("#training-run-status")).to_contain_text(
                            "Building historical", timeout=15000)
                        self.assertTrue(entered.is_set())
                        expect(page.locator("#training-start")).to_be_disabled()
                        choose("river-selector", "Isel")
                        expect(page.locator("#training-input-summary")).to_contain_text("No saved hourly preparation")
                        expect(page.locator("#global-activity")).to_have_attribute("data-training", "true")
                        page.get_by_text("Historical Measurements", exact=True).click()
                        release.set()
                        expect(page.locator("#global-activity")).to_have_attribute(
                            "data-training", "false", timeout=30000)
                        choose("river-selector", "Gail")
                        page.get_by_text("Model", exact=True).click()
                        page.locator("#model-tabs .tab").filter(has_text="Training").click()
                        expect(page.locator("#training-result")).to_contain_text("lightgbm.txt", timeout=30000)
                        expect(page.locator("#training-run-status")).to_have_text("Training complete.")
                        expect(page.locator("#training-start")).to_be_enabled()
                        expect(page.locator("#global-activity")).to_have_attribute("data-training", "false")
                        expect(page.locator("#training-result")).to_contain_text("History-only MAE")
                        expect(page.locator("#training-result")).to_contain_text(
                            "Holdout with historical weather in place of forecasts")
                        page.locator("#training-check").click()
                        expect(page.locator("#training-row-counts")).to_contain_text(
                            "Ready to train.", timeout=15000)
                        self.assertIsNotNone(saved_model(db, "gail", "1"))
                        self.assertIsNone(saved_model(db, "isel", "1"))
                        temperature.uncheck()
                        expect(page.locator("#training-result")).to_contain_text("No model for this selection")
                        temperature.check()
                        expect(page.locator("#training-result")).to_contain_text("lightgbm.txt")
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    release.set()
                    server.shutdown()
                    thread.join(10)


if __name__ == "__main__":
    unittest.main()

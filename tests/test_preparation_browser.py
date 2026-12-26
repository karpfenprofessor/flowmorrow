"""Opt-in local browser regression for preparation, linked chart zoom and rivers."""

import os
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

import plotly.graph_objects as go

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from helpers import lamah_preparation_fixture


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class PreparationBrowserTests(unittest.TestCase):
    @contextmanager
    def local_browser(self):
        from playwright.sync_api import sync_playwright
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            lamah_preparation_fixture(db)
            manager = DiscoveryManager(db)
            with (patch.object(manager, "start_discovery", return_value=None),
                  patch("flowmorrow.app.station_map", return_value=go.Figure())):
                app = create_app(db, manager)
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
                        yield db, app, page, errors
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)
                    db.close()

    def select_target(self, page):
        from playwright.sync_api import expect

        page.locator("#main-tabs .tab").filter(has_text="Model").click()
        page.locator("#preparation-target input").fill("Station 1")
        page.locator(".VirtualizedSelectOption").filter(has_text="Station 1").click()
        expect(page.locator("#preparation-selection-summary")).to_contain_text("4 hours", timeout=20000)
        expect(page.locator("#preparation-selection-summary")).not_to_contain_text("Common range")
        page.wait_for_load_state("networkidle")

    def test_slow_save_finishes_after_leaving_preparation(self):
        from playwright.sync_api import expect

        with self.local_browser() as (db, app, page, errors):
            self.select_target(page)
            entered, release = Event(), Event()
            original = db.prepare_measurements

            def slow_save(*args, **kwargs):
                report = kwargs.pop("report")

                def gated_report(step, status, message):
                    report(step, status, message)
                    if (step, status) == ("save", "running"):
                        entered.set()
                        if not release.wait(15):
                            raise RuntimeError("Test did not release save")

                return original(*args, report=gated_report, **kwargs)

            with patch.object(db, "prepare_measurements", slow_save):
                try:
                    page.locator("#preparation-start").click()
                    expect(page.locator("#preparation-run-status")).to_contain_text(
                        "Replacing only this river", timeout=10000)
                    self.assertTrue(entered.wait(5))
                    expect(page.locator("#global-activity")).to_have_attribute("data-preparing", "true")
                    expect(page.locator("#preparation-start")).to_be_disabled()
                    expect(page.locator("#preparation-steps .prep-step--running")).to_contain_text(
                        "Save preparation")
                    page.locator("#model-tabs .tab").filter(has_text="Training").click()
                    page.locator("#main-tabs .tab").filter(has_text="Historical Measurements").click()
                    release.set()
                    expect(page.locator("#global-activity")).to_have_attribute(
                        "data-preparing", "false", timeout=10000)
                    expect(page.locator("#global-activity")).to_have_attribute(
                        "data-active", "false", timeout=10000)
                    idle_polls = []
                    page.on("request", lambda request: idle_polls.append(request.url)
                            if "/_dash-update-component" in request.url and
                            request.post_data_json.get("changedPropIds") ==
                            ["preparation-poll.n_intervals"] else None)
                    page.wait_for_timeout(1600)
                    self.assertEqual(idle_polls, [])
                    page.locator("#main-tabs .tab").filter(has_text="Model").click()
                    page.locator("#model-tabs .tab").filter(has_text="Preparation").click()
                    expect(page.locator("#preparation-run-status")).to_have_text("Preparation complete.")
                    expect(page.locator("#preparation-steps .prep-step--running")).to_have_count(0)
                    expect(page.locator("#preparation-steps .prep-step--completed")).to_have_count(3)
                    self.assertFalse(app.flowmorrow_preparation.busy)
                    self.assertEqual(errors, [])
                finally:
                    release.set()
                    with app.flowmorrow_preparation.guard:
                        pass

    def test_failed_commit_stops_indicators_and_can_retry(self):
        from playwright.sync_api import expect

        with self.local_browser() as (db, app, page, errors):
            self.select_target(page)
            page.locator("#preparation-start").click()
            expect(page.locator("#preparation-run-status")).to_have_text("Preparation complete.")
            previous = db.prepared_summary()
            original_prepare, original_transaction = db.prepare_measurements, db.transaction

            @contextmanager
            def failed_commit():
                with original_transaction() as con:
                    yield con
                    raise RuntimeError("simulated commit failure")

            def fail_prepare(*args, **kwargs):
                with patch.object(db, "transaction", failed_commit):
                    return original_prepare(*args, **kwargs)

            with patch.object(db, "prepare_measurements", fail_prepare):
                page.locator("#preparation-start").click()
                expect(page.locator("#preparation-run-status")).to_have_text("simulated commit failure")
                expect(page.locator("#preparation-steps .prep-step--running")).to_have_count(0)
                expect(page.locator("#preparation-steps .prep-step--failed")).to_contain_text(
                    "Save preparation")
                expect(page.locator("#global-activity")).to_have_attribute("data-preparing", "false")
                expect(page.locator("#global-activity")).to_have_attribute("data-active", "false")
                expect(page.locator("#preparation-start")).to_be_enabled()
                self.assertEqual(db.prepared_summary(), previous)
            page.locator("#preparation-start").click()
            expect(page.locator("#preparation-run-status")).to_have_text("Preparation complete.")
            expect(page.locator("#preparation-steps .prep-step--completed")).to_have_count(3)
            expect(page.locator("#global-activity")).to_have_attribute("data-preparing", "false")
            expect(page.locator("#global-activity")).to_have_attribute("data-active", "false")
            self.assertNotEqual(db.prepared_summary()["run_id"], previous["run_id"])
            self.assertFalse(app.flowmorrow_preparation.busy)
            self.assertEqual(errors, [])

    def test_save_linked_chart_reset_and_river_switch(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            self.addCleanup(db.close)
            lamah_preparation_fixture(db)
            manager = DiscoveryManager(db)
            with (patch.object(manager, "start_discovery", return_value=None),
                  patch("flowmorrow.app.station_map", return_value=go.Figure())):
                app = create_app(db, manager)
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
                        page.locator("#main-tabs .tab").filter(has_text="Model").click()
                        field = page.locator("#preparation-target input")
                        field.fill("Station 1")
                        page.locator(".VirtualizedSelectOption").filter(
                            has_text="Station 1").click()
                        expect(page.locator("#preparation-selection-summary")).to_contain_text(
                            "4 hours", timeout=20000)
                        expect(page.locator("#preparation-coverage")).to_have_count(0)
                        required = page.locator(
                            '#preparation-basins tr[data-station="1"] td[data-variable="qobs"] input')
                        expect(required).to_be_checked()
                        expect(required).to_be_disabled()
                        expect(page.locator("#preparation-basins")).not_to_contain_text("Required")
                        expect(page.locator("#preparation-progress")).to_have_count(0)
                        expect(page.locator("#preparation-run-status")).to_be_empty()
                        checkbox = page.locator(
                            '#preparation-basins tr[data-station="2"] td[data-variable="swe"] input')
                        expect(checkbox).not_to_be_checked()
                        checkbox.check()
                        expect(page.locator(
                            '#preparation-measurements td[data-dash-column="label"]')).to_have_count(6)
                        checkbox.uncheck()
                        expect(page.locator(
                            '#preparation-measurements td[data-dash-column="label"]')).to_have_count(5)
                        checkbox.check()
                        expect(page.locator(
                            '#preparation-measurements td[data-dash-column="label"]')).to_have_count(6)
                        table_box = page.locator("#preparation-measurements").bounding_box()
                        button_box = page.locator("#preparation-start").bounding_box()
                        self.assertGreaterEqual(
                            button_box["y"] - (table_box["y"] + table_box["height"]), 20)
                        page.locator("#preparation-start").click()
                        expect(page.locator("#preparation-result")).to_contain_text(
                            "LamaH B", timeout=20000)
                        page.wait_for_function("""() => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            return graph?.data.length === 6 &&
                                new Set(graph.data.map(t => t.yaxis)).size === 4 &&
                                graph.data.some(t => t.y.includes(null));
                        }""")
                        page.evaluate("""async () => {
                            const graph = document.querySelector('#preparation-chart .js-plotly-plot');
                            await Plotly.relayout(graph, {
                                'xaxis.range': ['2024-01-01 02:00:00', '2024-01-01 03:00:00'],
                                'xaxis.autorange': false
                            });
                        }""")
                        page.locator("#preparation-chart-reset-dates").click()
                        page.wait_for_function("""() => document.querySelector(
                            '#preparation-chart .js-plotly-plot')?.layout.xaxis.autorange !== false""")
                        self.assertEqual(db.prepared_summary()["row_count"], 24)
                        river = page.locator("#river-selector input")
                        river.fill("Isel")
                        river.press("Enter")
                        expect(page.locator("#preparation-result")).to_contain_text(
                            "No dataset yet", timeout=20000)
                        page.wait_for_function("""() => document.querySelector(
                            '#preparation-chart .js-plotly-plot')?.data.length === 0""")
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)

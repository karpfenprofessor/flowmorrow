"""Opt-in real-browser workflow using deterministic offline provider responses."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_history import FakeClient


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class BrowserTests(unittest.TestCase):
    def test_sync_select_map_toggle_and_date_range(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            db = Database(directory)
            client = FakeClient()
            client.discover = Mock(wraps=client.discover)
            manager = SyncManager(db, lambda: client)
            app = create_app(db, manager)
            server = make_server("127.0.0.1", 0, app.server, threaded=True)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"),
                        headless=True,
                    )
                    page = browser.new_page(viewport={"width": 1500, "height": 1100})
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    expect(page.get_by_text("Historical Measurements", exact=True)).to_be_visible()
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "2 stations discovered", timeout=20000)
                    row = page.locator("#sync-stations-table tr").filter(has_text="Station 1")
                    checkbox = row.get_by_role("checkbox")
                    expect(checkbox).not_to_be_checked()
                    expect(page.locator("#sync-button")).to_be_disabled()
                    self.assertEqual(db.enabled_ids(), [])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 0)
                    checkbox.check()
                    page.locator("#apply-selection").click()
                    expect(page.locator("#action-status")).to_contain_text("Sync selection saved")
                    expect(page.locator("#sync-button")).to_be_enabled()
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-status")).to_contain_text(
                        "1 stations; 1 series imported; 0 failures", timeout=20000)
                    page.wait_for_function(
                        "() => document.querySelector('#discharge-chart .js-plotly-plot').data.length === 0")
                    expect(page.get_by_role("textbox", name="Start Date", exact=True)).to_have_value("2023-01-01")
                    expect(page.get_by_role("textbox", name="End Date", exact=True)).to_have_value("2023-12-31")
                    page.locator("#station-selector input").fill("Station 1")
                    page.locator("#station-selector input").press("Enter")
                    page.wait_for_function(
                        "() => document.querySelector('#discharge-chart .js-plotly-plot').data.length === 1")
                    page.wait_for_function("""() => document.querySelector('#station-map .js-plotly-plot')
                        .data.some(trace => trace.customdata.includes('1') && trace.marker.size[0] === 18)""")
                    page.evaluate("""() => {
                        const graph = document.querySelector('#station-map .js-plotly-plot');
                        const curve = graph.data.findIndex(trace => trace.customdata.includes('1'));
                        graph.emit('plotly_click', {points: [{customdata: '1', curveNumber: curve,
                          pointNumber: graph.data[curve].customdata.indexOf('1'), lon: 13, lat: 46.6}]});
                    }""")
                    page.wait_for_function(
                        "() => document.querySelector('#discharge-chart .js-plotly-plot').data.length === 0")
                    start = page.get_by_role("textbox", name="Start Date", exact=True)
                    start.fill("2023-12-01")
                    start.press("Enter")
                    with page.expect_response(
                        lambda r: "_dash-update-component" in r.url and
                        "stations-data" in (r.request.post_data or ""), timeout=10000):
                        pass
                    expect(start).to_have_value("2023-12-01")
                    page.locator("#latest-range").click()
                    expect(start).to_have_value("2023-01-01")
                    page.reload()
                    expect(checkbox).to_be_checked()
                    expect(page.locator("#discovery-status")).to_contain_text("2 stations discovered")
                    self.assertEqual(client.discover.call_count, 1)
                    page.locator("#refresh-stations").click()
                    expect(page.locator("#action-status")).to_contain_text("Refreshing")
                    expect(page.locator("#refresh-stations")).to_be_enabled(timeout=20000)
                    expect(checkbox).to_be_checked()
                    self.assertEqual(client.discover.call_count, 2)
                    self.assertEqual(len(db.query("SELECT * FROM sync_runs")), 1)
                    # Checkbox edits alone do not delete; cancelled apply preserves data.
                    checkbox.uncheck()
                    page.once("dialog", lambda dialog: dialog.dismiss())
                    page.locator("#apply-selection").click()
                    expect(page.locator("#action-status")).to_contain_text("Cancelled")
                    self.assertEqual(db.enabled_ids(), ["1"])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
                    page.once("dialog", lambda dialog: dialog.accept())
                    page.locator("#apply-selection").click()
                    expect(page.locator("#action-status")).to_contain_text("measurements and CSVs removed")
                    self.assertEqual(db.enabled_ids(), [])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 0)
                    self.assertEqual(list(db.archives.iterdir()), [])
                    self.assertEqual(len(db.query("SELECT * FROM sync_runs")), 1)
                    checkbox.check()
                    page.locator("#apply-selection").click()
                    expect(page.locator("#sync-button")).to_be_enabled()
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-history tbody tr")).to_have_count(2, timeout=20000)
                    expect(page.locator("#sync-history tbody tr").first.locator("td").nth(1)).to_have_text(
                        "success", timeout=20000)
                    expect(page.locator("#clear-data")).to_be_enabled(timeout=20000)
                    page.once("dialog", lambda dialog: dialog.accept())
                    page.locator("#clear-data").click()
                    expect(page.locator("#action-status")).to_contain_text("sync history cleared")
                    self.assertEqual(db.enabled_ids(), ["1"])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 0)
                    self.assertEqual(db.query("SELECT * FROM sync_runs"), [])
                    self.assertEqual(len(db.stations()), 2)
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=10)
                manager.guard.acquire(timeout=10)
                manager.guard.release()
                db.close()

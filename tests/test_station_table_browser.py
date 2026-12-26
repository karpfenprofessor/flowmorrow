"""Opt-in offline browser coverage of locked water station table rows."""

import os
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.app.views import station_map
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from helpers import station


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class StationTableBrowserTests(unittest.TestCase):
    def test_unmatched_water_stations_stay_shaded_and_disabled_after_sorting(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        def offline_map(stations, selected, river="gail", **kwargs):
            figure = station_map(stations, selected, river, **kwargs)
            figure.update_layout(map_style="white-bg")
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            self.addCleanup(db.close)
            db.save_stations([station("1"), station("2")], "gail")
            db.execute("UPDATE stations SET lamah_id=20 WHERE id='2'")
            # Existing selections are retained even though the station is unmatched.
            db.apply_selection(["1"], "gail")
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
                        page = browser.new_page(viewport={"width": 1440, "height": 1000})
                        page.route("**/*", lambda route: route.continue_()
                                   if route.request.url.startswith("http://127.0.0.1:")
                                   else route.abort())
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(f"http://127.0.0.1:{server.server_port}")
                        page.locator("#catchment-area-water-stations-panel summary").click()
                        table = page.locator("#catchment-area-water-stations-table")
                        unmatched = table.locator("tr").filter(has_text="Station 1")
                        matched = table.locator("tr").filter(has_text="Station 2")
                        unmatched_box = unmatched.get_by_role("checkbox")
                        matched_box = matched.get_by_role("checkbox")
                        expect(unmatched_box).to_be_checked()
                        expect(unmatched_box).to_be_disabled()
                        expect(matched_box).not_to_be_checked()
                        expect(matched_box).to_be_enabled()
                        page.wait_for_function("""() => {
                            const row = [...document.querySelectorAll(
                                '#catchment-area-water-stations-table tr')]
                                .find(tr => tr.innerText.includes('Station 1'));
                            if (!row || !row.classList.contains('station-row--unmatched')) return false;
                            const cells = [...row.querySelectorAll('td')];
                            return cells.length > 0 && cells.every(
                                cell => getComputedStyle(cell).backgroundColor === 'rgb(254, 226, 226)');
                        }""")

                        table.locator('th[data-dash-column="name"] .column-header--sort').click()
                        page.wait_for_function("""() => {
                            const rows = [...document.querySelectorAll(
                                '#catchment-area-water-stations-table tr')]
                                .filter(tr => tr.querySelector('td[data-dash-column="name"]'));
                            return rows.length === 2
                                && rows[0].innerText.includes('Station 1')
                                && rows[1].innerText.includes('Station 2');
                        }""")
                        expect(unmatched_box).to_be_checked()
                        expect(unmatched_box).to_be_disabled()
                        expect(matched_box).to_be_enabled()
                        page.wait_for_function("""() => {
                            const row = [...document.querySelectorAll(
                                '#catchment-area-water-stations-table tr')]
                                .find(tr => tr.innerText.includes('Station 1'));
                            return row?.classList.contains('station-row--unmatched')
                                && [...row.querySelectorAll('td')].every(
                                    cell => getComputedStyle(cell).backgroundColor
                                        === 'rgb(254, 226, 226)');
                        }""")
                        with page.expect_response(
                                lambda response: response.request.method == "POST"
                                and '"output":"catchment-area-water-selection-status.children"'
                                in (response.request.post_data or "")) as saved:
                            matched_box.check()
                        self.assertEqual(saved.value.status, 200)
                        self.assertEqual(db.selected_station_ids("gail"), ["1", "2"])
                        with page.expect_response(
                                lambda response: response.request.method == "POST"
                                and '"output":"catchment-area-water-selection-status.children"'
                                in (response.request.post_data or "")) as saved:
                            matched_box.uncheck()
                        self.assertEqual(saved.value.status, 200)
                        self.assertEqual(db.selected_station_ids("gail"), ["1"])
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)

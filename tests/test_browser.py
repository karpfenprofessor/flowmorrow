"""Opt-in real-browser workflow using deterministic offline provider responses."""

import os
import re
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

from flowmorrow.app import create_app
from flowmorrow.app.views import station_map
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_history import FakeClient


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class BrowserTests(unittest.TestCase):
    def test_model_subtabs_are_empty_and_aligned_with_parent(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        def offline_map(stations, selected, river="gail"):
            figure = station_map(stations, selected, river)
            figure.update_layout(map_style="white-bg")
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            manager = SyncManager(db, lambda: FakeClient())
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
                    page = browser.new_page()
                    page.route("**/*", lambda route: route.continue_()
                               if route.request.url.startswith("http://127.0.0.1:")
                               else route.abort())
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    model = page.locator("#main-tabs .tab").filter(has_text="Model")
                    for width in (1440, 390):
                        page.set_viewport_size({"width": width, "height": 900})
                        model.click()
                        submenu = page.locator(".model-subtabs")
                        expect(submenu).to_be_visible()
                        parent_box = model.bounding_box()
                        submenu_box = submenu.bounding_box()
                        self.assertAlmostEqual(parent_box["x"], submenu_box["x"], delta=1)
                        self.assertAlmostEqual(parent_box["width"], submenu_box["width"], delta=1)
                        self.assertGreaterEqual(submenu_box["y"],
                                                parent_box["y"] + parent_box["height"] - 1)
                        for label in ("Preparation", "Training"):
                            tab = page.locator("#model-tabs .tab").filter(has_text=label)
                            tab.click()
                            expect(tab).to_have_class(re.compile(r"\bmodel-subtab--selected\b"))
                            expect(submenu.locator(".tab-content")).to_be_empty()
                        page.get_by_text("Forecast", exact=True).click()
                        expect(submenu).not_to_be_visible()
                    page.get_by_text("Historical Measurements", exact=True).click()
                    expect(page.locator("#refresh-stations")).to_be_visible()
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=10)
                manager.guard.acquire(timeout=10)
                manager.guard.release()
                db.close()

    def test_switch_rivers_with_shared_measurements_and_independent_checkboxes(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server
        from test_history import station

        def offline_map(stations, selected, river="gail"):
            figure = station_map(stations, selected, river)
            figure.update_layout(map_style="white-bg")
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            client = FakeClient()
            client.discover = Mock(side_effect=lambda river: (
                [station("1"), station("2")] if river == "gail"
                else [station("1"), station("3")]))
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
                    page.route("**/*", lambda route: route.continue_()
                               if route.request.url.startswith("http://127.0.0.1:")
                               else route.abort())
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "2 stations discovered", timeout=20000)

                    def choose(label):
                        field = page.locator("#river-selector input")
                        field.fill(label)
                        field.press("Enter")

                    def checkbox(sid):
                        return page.locator("#sync-stations-table tr").filter(
                            has_text=f"Station {sid}").get_by_role("checkbox")

                    checkbox("1").check()
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-status")).to_contain_text(
                        "1 series imported", timeout=20000)
                    choose("Isel")
                    expect(checkbox("3")).to_be_visible(timeout=20000)
                    expect(checkbox("1")).not_to_be_checked()
                    expect(page.locator("#sync-button")).to_be_disabled()
                    self.assertEqual(db.enabled_ids("gail"), ["1"])
                    self.assertEqual(db.enabled_ids("isel"), [])
                    expect(page.get_by_role("textbox", name="End Date", exact=True)).to_have_value("2023-12-31")
                    checkbox("1").check()
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    page.wait_for_function(
                        "() => document.querySelector('#discharge-chart .js-plotly-plot').data.length === 1")
                    # Previously downloaded data is shown without an Isel download.
                    self.assertEqual(db.query("SELECT river_id FROM sync_runs"), [{"river_id": "gail"}])
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-status")).to_contain_text(
                        "1 series imported", timeout=20000)
                    self.assertEqual(len(db.query("SELECT * FROM observations")), 4)
                    self.assertEqual(len(list(db.archives.glob("*.csv"))), 1)
                    checkbox("1").uncheck()
                    expect(page.locator("#sync-button")).to_be_disabled(timeout=10000)
                    choose("Gail")
                    expect(checkbox("2")).to_be_visible(timeout=10000)
                    expect(checkbox("1")).to_be_checked()
                    choose("Isel")
                    expect(checkbox("3")).to_be_visible(timeout=10000)
                    expect(checkbox("1")).not_to_be_checked()
                    expect(page.locator("#clear-data")).to_have_count(0)
                    self.assertEqual(len(db.query("SELECT * FROM observations")), 4)
                    self.assertEqual(db.enabled_ids("gail"), ["1"])
                    self.assertEqual(client.discover.call_count, 2)
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=10)
                manager.guard.acquire(timeout=10)
                manager.guard.release()
                db.close()

    def test_table_selection_reload_and_date_range(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        def offline_map(stations, selected, river="gail"):
            figure = station_map(stations, selected, river)
            figure.update_layout(map_style="white-bg")
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            client = FakeClient()
            client.discover = Mock(wraps=client.discover)
            manager = SyncManager(db, lambda: client)
            app = create_app(db, manager)
            server = make_server("127.0.0.1", 0, app.server, threaded=True)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            release_discovery = Event()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        channel=os.environ.get("FLOWMORROW_BROWSER_CHANNEL", "chrome"),
                        headless=True,
                    )
                    page = browser.new_page(viewport={"width": 1500, "height": 1100})
                    page.route("**/*", lambda route: route.continue_()
                               if route.request.url.startswith("http://127.0.0.1:")
                               else route.abort())
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    expect(page.get_by_text("Historical Measurements", exact=True)).to_be_visible()
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "2 stations discovered", timeout=20000)
                    row = page.locator("#sync-stations-table tr").filter(has_text="Station 1")
                    expect(page.locator("#discovery-log")).not_to_be_visible()
                    checkbox = row.get_by_role("checkbox")
                    expect(checkbox).not_to_be_checked()
                    expect(page.locator("#sync-button")).to_be_disabled()
                    self.assertEqual(db.enabled_ids(), [])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 0)
                    row.locator('td[data-dash-column="name"]').click()
                    expect(page.locator("#sync-stations-table .cell--selected")).to_have_count(0)
                    expect(checkbox).not_to_be_checked()
                    checkbox.check()
                    expect(page.locator("#sync-button")).to_be_enabled()
                    expect(page.locator("#selection-status")).to_be_empty()
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-log-panel")).to_have_attribute("open", "")
                    expect(page.locator("#sync-status")).to_contain_text(
                        "1 stations; 1 series imported; 0 failures", timeout=20000)
                    expect(page.locator("#sync-details")).to_be_visible()
                    expect(page.locator("#sync-details")).to_contain_text("Station 1")
                    expect(page.locator("#sync-details")).to_contain_text("4 new; 0 revised")
                    page.locator("#sync-log-panel summary").click()
                    expect(page.locator("#sync-details")).not_to_be_visible()
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-log-panel")).to_have_attribute("open", "")
                    expect(page.locator("#sync-status")).to_contain_text(
                        "1 stations; 1 series imported; 0 failures", timeout=20000)
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    page.locator("#sync-log-panel summary").click()
                    expect(page.get_by_role("textbox", name="Start Date", exact=True)).to_have_value("2023-01-01")
                    expect(page.get_by_role("textbox", name="End Date", exact=True)).to_have_value("2023-12-31")
                    expect(page.locator("#station-selector")).to_have_count(0)
                    expect(page.locator("#apply-selection")).to_have_count(0)
                    page.wait_for_function(
                        "() => document.querySelector('#discharge-chart .js-plotly-plot').data.length === 1")
                    page.wait_for_function("""() => document.querySelector('#station-map .js-plotly-plot')
                        .data.some(trace => trace.customdata.includes('1') &&
                            trace.marker.color === '#0072B2' && trace.marker.symbol === 'circle')""")
                    page.evaluate("""() => {
                        const graph = document.querySelector('#station-map .js-plotly-plot');
                        const curve = graph.data.findIndex(trace => trace.customdata.includes('1'));
                        graph.emit('plotly_click', {points: [{customdata: '1', curveNumber: curve,
                          pointNumber: graph.data[curve].customdata.indexOf('1'), lon: 13, lat: 46.6}]});
                    }""")
                    expect(checkbox).to_be_checked()
                    checkbox.uncheck()
                    expect(page.locator("#sync-button")).to_be_disabled(timeout=10000)
                    page.wait_for_function(
                        "() => document.querySelector('#discharge-chart .js-plotly-plot').data.length === 0")
                    self.assertEqual(db.enabled_ids(), [])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
                    self.assertEqual(len(list(db.archives.iterdir())), 1)
                    checkbox.check()
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    start = page.get_by_role("textbox", name="Start Date", exact=True)
                    start.fill("2023-12-01")
                    start.press("Enter")
                    with page.expect_response(
                        lambda r: "_dash-update-component" in r.url and
                        "stations-data" in (r.request.post_data or ""), timeout=10000):
                        pass
                    expect(start).to_have_value("2023-12-01")
                    page.reload()
                    expect(checkbox).to_be_checked()
                    expect(page.locator("#sync-details")).not_to_be_visible()
                    expect(page.locator("#discovery-log")).not_to_be_visible()
                    page.locator("#discovery-log-panel summary").click()
                    expect(page.locator("#discovery-log")).to_be_visible()
                    expect(page.locator("#discovery-status")).to_contain_text("2 stations discovered")
                    self.assertEqual(client.discover.call_count, 1)
                    page.once("dialog", lambda dialog: dialog.dismiss())
                    page.locator("#refresh-stations").click()
                    expect(page.locator("#action-status")).to_be_empty()
                    self.assertEqual(db.enabled_ids(), ["1"])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
                    self.assertEqual(client.discover.call_count, 1)
                    page.locator("#discovery-log-panel summary").click()
                    expect(page.locator("#discovery-log")).not_to_be_visible()
                    def delayed_discovery(river):
                        if not release_discovery.wait(20):
                            raise RuntimeError("Test did not release discovery")
                        return FakeClient().discover(river)
                    client.discover.side_effect = delayed_discovery
                    page.once("dialog", lambda dialog: dialog.accept())
                    page.locator("#refresh-stations").click()
                    expect(page.locator("#discovery-log")).to_be_visible()
                    expect(page.locator("#discovery-log")).to_contain_text("shared data retained")
                    expect(page.locator("#discovery-log")).to_contain_text("Querying available stations")
                    self.assertNotIn("Discovery success", page.locator("#discovery-log").inner_text())
                    release_discovery.set()
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "2 stations discovered", timeout=20000)
                    expect(page.locator("#discovery-log")).to_contain_text("Checking measurements 1/2")
                    expect(page.locator("#discovery-log")).to_contain_text("Discovery success")
                    page.reload()
                    expect(page.locator("#discovery-log-panel summary")).to_be_visible()
                    expect(page.locator("#discovery-log")).not_to_be_visible()
                    expect(checkbox).not_to_be_checked()
                    self.assertEqual(client.discover.call_count, 2)
                    self.assertEqual(db.enabled_ids(), [])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
                    self.assertEqual(len(list(db.archives.iterdir())), 1)
                    self.assertEqual(len(db.query("SELECT * FROM sync_runs")), 2)
                    self.assertEqual(len(db.query("SELECT * FROM discovery_runs")), 1)
                    checkbox.check()
                    expect(page.locator("#sync-button")).to_be_enabled(timeout=10000)
                    page.locator("#sync-button").click()
                    expect(page.locator("#sync-history .history-run")).to_have_count(3, timeout=20000)
                    expect(page.locator("#sync-history .history-run > summary .history-badge").first).to_have_text(
                        "Successful", timeout=20000)
                    expect(page.locator("#clear-data")).to_have_count(0)
                    for column in ("coverage", "stored_rows"):
                        expect(page.locator(
                            f'#sync-stations-table th[data-dash-column="{column}"]')).to_have_count(0)
                    self.assertEqual(db.enabled_ids(), ["1"])
                    self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
                    self.assertEqual(len(db.query("SELECT * FROM sync_runs")), 3)
                    self.assertEqual(len(db.stations()), 2)
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                release_discovery.set()
                server.shutdown()
                thread.join(timeout=10)
                manager.guard.acquire(timeout=10)
                manager.guard.release()
                db.close()

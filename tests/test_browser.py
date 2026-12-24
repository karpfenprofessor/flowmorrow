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
class BrowserTests(unittest.TestCase):
    def test_model_subtabs_and_preparation_are_aligned_with_parent(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server
        from test_history import series, station

        def offline_map(stations, selected, river="gail"):
            figure = station_map(stations, selected, river)
            figure.update_layout(map_style="white-bg")
            return figure

        with TemporaryDirectory() as directory, patch("flowmorrow.app.station_map", offline_map):
            db = Database(directory)
            db.save_stations([station()])
            daily = series()
            level = {**daily, "id": "level", "parameter": "water_level", "unit": "cm"}
            monthly = {**daily, "id": "monthly", "frequency": "monthly"}
            db.save_series("1", [daily, level, monthly])
            db.apply_selection(["1"])
            for sid, days in [(daily["id"], (1, 2, 4, 5)), ("level", (2, 3, 4))]:
                for day in days:
                    db.execute("INSERT INTO observations (series_id, day, value) VALUES (?, ?, ?)",
                               [sid, f"2024-01-{day:02}", 1])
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
                    page.locator("#model-frequency-toggle").click()
                    for width in (1440, 390):
                        page.set_viewport_size({"width": width, "height": 900})
                        historical = page.locator("#main-tabs .tab").filter(
                            has_text="Historical Measurements")
                        open_tab(page, historical)
                        submenu = page.locator("#historical-tabs")
                        expect(submenu).to_be_visible()
                        for dimension in ("x", "width"):
                            self.assertAlmostEqual(submenu.bounding_box()[dimension],
                                                   historical.bounding_box()[dimension], delta=1)
                        daily_tab = submenu.locator(".tab").filter(has_text="Daily")
                        expect(daily_tab).to_have_class(re.compile(r"\bmodel-subtab--selected\b"))
                        expect(page.locator("#sync-stations-table")).to_be_visible()
                        hourly_tab = submenu.locator(".tab").filter(has_text="Hourly")
                        open_tab(page, hourly_tab)
                        expect(hourly_tab).to_have_class(re.compile(r"\bmodel-subtab--selected\b"))
                        expect(page.locator("#hourly-water-stations-table")).to_be_visible()
                        expect(page.locator("#hourly-weather-stations-table")).to_be_visible()
                        expect(page.locator("#hourly-station-map")).to_be_visible()
                        expect(page.locator("#sync-stations-table")).to_have_count(0)
                        expect(page.locator(".content-grid")).to_have_count(1)
                        catchment_tab = submenu.locator(".tab").filter(has_text="Catchment Area")
                        open_tab(page, catchment_tab)
                        expect(catchment_tab).to_have_class(
                            re.compile(r"\bmodel-subtab--selected\b"))
                        expect(page.locator("#catchment-area-water-stations-table")).to_be_visible()
                        expect(page.locator("#hourly-water-stations-table")).to_have_count(0)
                        open_tab(page, daily_tab)
                        expect(page.locator("#sync-stations-table")).to_be_visible()
                        forecast = page.locator("#main-tabs .tab").filter(has_text="Forecast")
                        open_tab(page, forecast)
                        weather = page.locator("#forecast-tabs .tab")
                        expect(weather).to_have_text("Weather")
                        for dimension in ("x", "width"):
                            self.assertAlmostEqual(weather.bounding_box()[dimension],
                                                   forecast.bounding_box()[dimension], delta=1)
                        open_tab(page, model)
                        submenu = page.locator("#model-tabs")
                        expect(submenu).to_be_visible()
                        parent_box = model.bounding_box()
                        submenu_box = page.locator("#model-tabs").bounding_box()
                        self.assertAlmostEqual(parent_box["x"], submenu_box["x"], delta=1)
                        self.assertAlmostEqual(parent_box["width"], submenu_box["width"], delta=1)
                        self.assertGreaterEqual(submenu_box["y"],
                                                parent_box["y"] + parent_box["height"] - 1)
                        for label in ("Preparation", "Training"):
                            tab = page.locator("#model-tabs .tab").filter(has_text=label)
                            open_tab(page, tab)
                            expect(tab).to_have_class(re.compile(r"\bmodel-subtab--selected\b"))
                            if label == "Preparation":
                                expect(page.locator("#preparation-measurements")).to_be_visible()
                                page.evaluate("window.scrollTo(0, 400)")
                                self.assertGreater(page.evaluate("window.scrollY"), 100)
                                header = page.locator(".app-header").bounding_box()
                                main = page.locator("#main-tabs").bounding_box()
                                sub = page.locator("#model-tabs").bounding_box()
                                self.assertAlmostEqual(main["y"], header["height"], delta=1)
                                self.assertAlmostEqual(sub["y"], main["y"] + main["height"], delta=1)
                                page.evaluate("window.scrollTo(0, 0)")
                                expect(page.locator("#preparation-chart")).to_be_visible()
                                table = page.locator("#preparation-measurements")
                                expect(table).to_contain_text("2024-01-05")
                                expect(table.locator("th.dash-filter")).to_have_count(0)
                                expect(page.locator("#preparation-water-categories")).to_be_visible()
                                expect(page.locator("#preparation-weather-categories")).to_be_visible()
                                # Headers and body must share the same column boundaries,
                                # even when the narrow viewport scrolls the table horizontally.
                                alignment = table.evaluate("""table => {
                                    const columns = ['name', 'measurement', 'first_day',
                                        'last_day', 'valid_count', 'missing_count'];
                                    return columns.map(column => {
                                        const cells = [...table.querySelectorAll(
                                            `[data-dash-column="${column}"]`)];
                                        const header = cells.find(c => c.classList.contains('dash-header'));
                                        const data = cells.find(c => c.classList.contains('dash-cell'));
                                        return [header, data].map(cell => {
                                            const rect = cell.getBoundingClientRect();
                                            return {left: rect.left, width: rect.width};
                                        });
                                    });
                                }""")
                                for header, body in alignment:
                                    self.assertAlmostEqual(header["left"], body["left"], delta=1)
                                    self.assertAlmostEqual(header["width"], body["width"], delta=1)
                                if width == 1440:
                                    start = page.locator("#preparation-start")
                                    expect(start).to_be_disabled()
                                    water_filter = page.locator("#preparation-water-categories")
                                    measurement_filter = water_filter.locator("input")
                                    measurement_filter.fill("discharge")
                                    measurement_filter.press("Enter")
                                    expect(table).not_to_contain_text("Daily mean water level")
                                    table.locator("tr").filter(has_text="Daily mean discharge").get_by_role(
                                        "checkbox").check()
                                    expect(start).to_be_enabled()
                                    measurement_filter.fill("water level")
                                    measurement_filter.press("Enter")
                                    table.locator("tr").filter(has_text="Daily mean water level").get_by_role(
                                        "checkbox").check()
                                    expect(page.locator("#preparation-selection-summary")).to_contain_text(
                                        "2024-01-02 → 2024-01-04")
                                    # Hide an already checked input; the run must still include it.
                                    water_filter.locator(".Select-value-icon").first.click()
                                    expect(table).not_to_contain_text("Daily mean discharge")
                                    expect(page.locator("#preparation-selection-summary")).to_contain_text(
                                        "2 measurements selected")
                                    entered, release = Event(), Event()
                                    original = db.prepare_measurements

                                    def gated_prepare(ids, river, run_id, report, frequency="daily"):
                                        def observe(step, status, message):
                                            report(step, status, message)
                                            if step == "trim" and status == "running":
                                                entered.set()
                                                if not release.wait(15):
                                                    raise RuntimeError("Browser did not release test gate")
                                        return original(ids, river, run_id, observe, frequency)

                                    with patch.object(db, "prepare_measurements", gated_prepare):
                                        try:
                                            start.click()
                                            expect(page.locator("#preparation-run-status")).to_have_text(
                                                "Running…", timeout=10000)
                                            self.assertTrue(entered.is_set())
                                            expect(page.locator(".prep-step--running")).to_contain_text("Trim & align")
                                            expect(start).to_be_disabled()
                                            expect(page.locator("#global-activity")).to_have_attribute(
                                                "data-preparing", "true")
                                        finally:
                                            release.set()
                                        expect(page.locator("#preparation-run-status")).to_have_text(
                                            "Complete", timeout=15000)
                                    expect(page.locator(".prep-step--completed")).to_have_count(3)
                                    expect(page.locator("#preparation-result")).to_contain_text(
                                        "2024-01-02 → 2024-01-04")
                                    self.assertEqual(db.prepared_summary()["row_count"], 6)
                                    self.assertEqual(db.prepared_summary()["missing_count"], 1)
                                    expect(page.locator("#global-activity")).to_have_attribute(
                                        "data-preparing", "false")
                                    weather_filter = page.locator("#preparation-weather-categories")
                                    weather_filter.locator("input").fill("precipitation")
                                    weather_filter.locator("input").press("Enter")
                                    water_filter.locator(".Select-clear-zone").click()
                                    expect(page.locator("#preparation-table-empty")).to_contain_text(
                                        "No measurements match")
                                    expect(start).to_be_enabled()
                                    weather_filter.locator(".Select-clear-zone").click()
                                    expect(table).to_contain_text("Daily mean discharge")
                                    expect(table.locator("tr").filter(has_text="Daily mean discharge").get_by_role(
                                        "checkbox")).to_be_checked()
                                    expect(table.locator("tr").filter(has_text="Daily mean water level").get_by_role(
                                        "checkbox")).to_be_checked()
                                    screenshot = os.environ.get("FLOWMORROW_PREPARATION_SCREENSHOT")
                                    if screenshot:
                                        page.screenshot(path=screenshot, full_page=True)
                                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                            else:
                                expect(page.locator("#preparation-start")).not_to_be_visible()
                        open_tab(page, page.get_by_text("Forecast", exact=True))
                        expect(submenu).not_to_be_visible()
                    open_tab(page, page.get_by_text("Historical Measurements", exact=True))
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
                    page.locator("#model-frequency-toggle").click()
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
                    page.locator("#model-frequency-toggle").click()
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
                    page.locator("#model-frequency-toggle").click()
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
                    page.locator("#model-frequency-toggle").click()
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

    def test_hourly_selection_map_and_river_switching_are_independent_from_daily(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server
        from test_history import station

        def offline_map(stations, selected, river="gail"):
            figure = station_map(stations, selected, river)
            figure.update_layout(map_style="white-bg")
            return figure

        def wait_for(predicate):
            for _ in range(100):
                if predicate():
                    return
                page.wait_for_timeout(100)
            self.fail("Timed out waiting for browser state")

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
                    step = ["init"]
                    page.on("pageerror", lambda error: errors.append(
                        (step[0], getattr(error, "stack", None) or str(error))))
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    page.locator("#model-frequency-toggle").click()
                    expect(page.locator("#discovery-status")).to_contain_text(
                        "2 stations discovered", timeout=20000)

                    def choose_tab(label):
                        step[0] = f"open {label}"
                        open_tab(page, page.locator("#historical-tabs .tab").filter(has_text=label))

                    def select_river(label):
                        step[0] = f"river {label}"
                        field = page.locator("#river-selector input")
                        field.fill(label)
                        field.press("Enter")

                    def checkbox(prefix, sid):
                        return page.locator(f"#{prefix}-stations-table tr").filter(
                            has_text=f"Station {sid}").get_by_role("checkbox")

                    choose_tab("Hourly")
                    expect(page.locator("#hourly-water-stations-table")).to_be_visible()
                    hourly_one = checkbox("hourly-water", "1")
                    expect(hourly_one).not_to_be_checked()
                    step[0] = "hourly check 1"
                    hourly_one.check()
                    wait_for(lambda: db.hourly_enabled_ids("gail") == ["1"])
                    self.assertEqual(db.enabled_ids("gail"), [])
                    page.wait_for_function("""() => {
                        const graph = document.querySelector('#hourly-station-map .js-plotly-plot');
                        return graph && graph.data.some(trace =>
                            trace.customdata.includes('1') && trace.marker.color === '#0072B2'
                            && trace.marker.size === 14)
                            && graph.data.some(trace => trace.customdata.includes('2')
                                && trace.marker.color === '#9ca3af'
                                && trace.marker.size === 10);
                    }""")
                    choose_tab("Daily")
                    expect(checkbox("sync", "1")).not_to_be_checked()
                    step[0] = "daily check 2"
                    checkbox("sync", "2").check()
                    wait_for(lambda: db.enabled_ids("gail") == ["2"])
                    page.wait_for_function("""() => {
                        const graph = document.querySelector('#station-map .js-plotly-plot');
                        return graph && graph.data.some(trace =>
                            trace.customdata.includes('2') && trace.marker.color === '#0072B2');
                    }""")
                    choose_tab("Hourly")
                    expect(checkbox("hourly-water", "1")).to_be_checked()
                    expect(checkbox("hourly-water", "2")).not_to_be_checked()
                    select_river("Isel")
                    hourly_three = checkbox("hourly-water", "3")
                    expect(hourly_three).to_be_visible(timeout=20000)
                    expect(checkbox("hourly-water", "1")).not_to_be_checked()
                    step[0] = "hourly check 3"
                    hourly_three.check()
                    wait_for(lambda: db.hourly_enabled_ids("isel") == ["3"])
                    page.wait_for_function("""() => {
                        const graph = document.querySelector('#hourly-station-map .js-plotly-plot');
                        return graph && graph.data.some(trace =>
                            trace.customdata.includes('3') && trace.marker.color === '#0072B2')
                            && graph.data.every(trace => !trace.customdata.includes('2'));
                    }""")
                    select_river("Gail")
                    expect(checkbox("hourly-water", "1")).to_be_checked(timeout=20000)
                    expect(checkbox("hourly-water", "2")).not_to_be_checked()
                    page.wait_for_function("""() => {
                        const hourly = document.querySelector('#hourly-station-map .js-plotly-plot');
                        return hourly && hourly.data.some(trace =>
                            trace.customdata.includes('1') && trace.marker.color === '#0072B2')
                            && hourly.data.every(trace => !trace.customdata.includes('3'));
                    }""")
                    self.assertEqual(db.hourly_enabled_ids("gail"), ["1"])
                    self.assertEqual(db.enabled_ids("gail"), ["2"])
                    self.assertEqual(len(errors), 0,
                                     "\n".join(f"{s}: {t}" for s, t in errors))
                    browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=10)
                manager.guard.acquire(timeout=10)
                manager.guard.release()
                db.close()

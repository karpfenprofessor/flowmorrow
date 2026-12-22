"""Opt-in browser checks for history disclosures, using an offline preview."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch, PropertyMock

from preview_sync_history import preview_app


@unittest.skipUnless(os.environ.get("FLOWMORROW_BROWSER_TESTS") == "1",
                     "Set FLOWMORROW_BROWSER_TESTS=1 and install the test extra")
class SyncHistoryBrowserTests(unittest.TestCase):
    def test_disclosures_survive_polling_and_new_runs(self):
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        with TemporaryDirectory() as directory:
            app, offline = preview_app(directory)
            db = app.flowmorrow_database
            # Simulate ongoing background work: idle pages no longer poll.
            with offline, patch.object(type(app.flowmorrow_sync), "busy",
                                       new_callable=PropertyMock, return_value=True):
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
                        panel = page.locator("#sync-history-panel")
                        summary = page.locator("#sync-history-summary")
                        expect(summary).to_contain_text("Successful")
                        expect(panel).not_to_have_attribute("open", "")
                        expect(page.locator(".history-run")).to_have_count(4)
                        summary.click()
                        first = page.locator(".history-run").first
                        first.locator(":scope > summary").click()
                        expect(first.locator("table")).to_be_visible()
                        expect(first).to_contain_text("Daily mean discharge · daily · m³/s")
                        technical = first.locator(".history-technical").last
                        technical.locator("summary").click()
                        expect(technical.locator("dl")).to_be_visible()

                        # Force actual content changes through polling, not just idle refreshes.
                        latest = db.query("SELECT id FROM sync_runs WHERE status='success'")[0]["id"]
                        db.execute("UPDATE sync_runs SET message='Polling update preserved state' WHERE id=?",
                                   [latest])
                        expect(first).to_contain_text("Polling update preserved state", timeout=10000)
                        expect(first.locator("table")).to_be_visible()
                        expect(technical.locator("dl")).to_be_visible()
                        app.flowmorrow_sync.sync_now()
                        expect(page.locator(".history-run")).to_have_count(5, timeout=10000)
                        previous = page.locator(".history-run").nth(1)
                        expect(previous.locator("table")).to_be_visible()
                        expect(previous.locator(".history-technical").last.locator("dl")).to_be_visible()
                        expect(page.locator(".history-run").first).not_to_have_attribute("open", "")

                        # Capture review artifacts if requested, outside the repository.
                        artifacts = os.environ.get("FLOWMORROW_REVIEW_ARTIFACTS")
                        if artifacts:
                            folder = Path(artifacts)
                            folder.mkdir(parents=True, exist_ok=True)
                            panel.screenshot(path=str(folder / "sync-history-desktop.png"))
                            page.set_viewport_size({"width": 390, "height": 844})
                            panel.screenshot(path=str(folder / "sync-history-mobile.png"))
                            self.assertLessEqual(panel.evaluate(
                                "element => element.getBoundingClientRect().right"), 390)
                            self.assertTrue(panel.evaluate(
                                "element => element.scrollWidth <= element.clientWidth"))
                        summary.click()
                        db.execute("UPDATE sync_runs SET message='Collapsed polling update' WHERE id=?",
                                   [latest])
                        expect(previous).to_contain_text("Collapsed polling update", timeout=10000)
                        expect(panel).not_to_have_attribute("open", "")
                        page.reload()
                        page.locator("#model-frequency-toggle").click()
                        expect(summary).to_contain_text("Successful")
                        expect(panel).not_to_have_attribute("open", "")
                        summary.click()
                        for card in page.locator(".history-run").all():
                            expect(card).not_to_have_attribute("open", "")
                        expect(page.locator("#clear-data")).to_have_count(0)
                        expect(page.locator(".history-run")).to_have_count(5)
                        self.assertEqual(errors, [])
                        browser.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=10)
                    db.close()

"""Offline sync history presentation and polling regression tests."""

import json
import unittest
from tempfile import TemporaryDirectory

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.app.history import duration, history_view
from flowmorrow.storage.database import Database
from test_app import find
from test_history import FakeClient
from flowmorrow.sync import SyncManager


def text(component):
    if isinstance(component, (list, tuple)):
        return " ".join(text(child) for child in component)
    if hasattr(component, "children"):
        return text(component.children)
    return "" if component is None else str(component)


class SyncHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.client = FakeClient()
        self.manager = SyncManager(self.db, lambda: self.client)
        self.app = create_app(self.db, self.manager)
        callback = next(value["callback"].__wrapped__
                        for key, value in self.app.callback_map.items()
                        if "sync-details.children" in key)
        self.refresh = lambda ticks, request, *state: callback(ticks, request, "gail", *state)

    def sync(self):
        self.manager.discover_now()
        self.manager.apply_selection(["1"])
        self.manager.sync_now()

    def test_collapsed_layout_and_empty_state(self):
        panel = find(self.app.layout, "sync-history-panel")
        self.assertFalse(panel.open)
        self.assertIsNotNone(find(panel, "sync-history-summary"))
        result = self.refresh(0, None, [], None, None, 0)
        self.assertIn("No sync history yet", text(result[4]))
        self.assertIn("No syncs yet", text(result[13]))
        self.assertFalse(any("sync-history-panel.open" in key for key in self.app.callback_map))

    def test_sync_log_has_readable_measurements_download_range_and_duration(self):
        self.sync()
        self.db.execute("""
            UPDATE sync_items SET started_at='2026-12-21T12:00:00+00:00',
                finished_at='2026-12-21T12:00:05+00:00'
        """)
        log = self.refresh(0, None, [], None, None, 0)[5]
        for expected in ("Station 1 (HZB 1)", "Catalogue check: success",
                         "Discharge (daily, m³/s): success", "4 new; 0 revised; 4 rows parsed",
                         "downloaded dates 2023-01-01 → 2024-01-01", "duration: 5s"):
            self.assertIn(expected, log)
        self.assertNotIn("Q-Tagesmittel", log)

    def test_failed_or_running_download_does_not_claim_a_downloaded_range(self):
        self.sync()
        self.client.fail = True
        self.manager.sync_now()
        log = self.refresh(0, None, [], None, None, 0)[5]
        self.assertIn("Discharge (daily, m³/s): failed", log)
        self.assertIn("Error: CSV not downloadable", log)
        self.assertNotIn("downloaded dates", log)
        self.assertNotIn("rows parsed", log)
        self.db.execute("""
            UPDATE sync_items SET status='running', finished_at=NULL
            WHERE run_id=(SELECT id FROM sync_runs ORDER BY started_at DESC LIMIT 1)
        """)
        log = self.refresh(0, None, [], None, None, 0)[5]
        self.assertIn("duration: In progress", log)
        self.assertNotIn("downloaded dates", log)

    def test_run_details_and_counts_exclude_catalogue_checks(self):
        self.sync()
        result = self.refresh(0, None, [], None, None, 0)
        body = text(result[4])
        for expected in ("1 stations processed", "1 series imported", "4 new", "0 revised",
                         "0 failures", "Station 1", "HZB 1", "Catalogue check",
                         "Daily mean discharge · daily · m³/s", "Rows parsed", "Successful",
                         "Technical details", "https://example.test/download",
                         "older files may no longer exist"):
            self.assertIn(expected, body)
        card = result[4][1]
        self.assertFalse(card.open)
        self.assertEqual(card.key, result[14]["runs"][0]["id"])

    def test_unchanged_poll_does_not_replace_history(self):
        self.sync()
        first = self.refresh(0, None, [], None, None, 0)
        second = self.refresh(1, None, [], None, None, 0, json.loads(json.dumps(first[14])))
        self.assertIs(second[4], no_update)
        self.assertIs(second[13], no_update)
        self.assertIs(second[14], no_update)
        self.client.fail = True
        self.manager.sync_now()
        third = self.refresh(2, None, [], None, None, 0, first[14])
        self.assertIn("Partial", text(third[13]))
        self.assertIn("CSV not downloadable", text(third[4]))
        self.assertIn("1 failures", text(third[4]))
        self.assertEqual(len(third[14]["runs"]), 2)

    def test_missing_metadata_and_incomplete_rows(self):
        run = dict(id="old", started_at="2026-12-21T12:00:00", finished_at=None,
                   status="interrupted", message=None)
        item = dict(id="item", run_id="old", station_id="99", series_id="missing-series",
                    started_at=run["started_at"], finished_at=None, status="interrupted",
                    inserted=None, updated=None, row_count=None, error="Full\nerror message")
        summary, body = history_view([run], [item])
        self.assertIn("Interrupted", text(summary))
        self.assertIn("missing-series", text(body))
        self.assertIn("HZB 99", text(body))
        self.assertIn("— new", text(body))
        self.assertIn("Full\nerror message", text(body))
        self.assertNotIn("In progress", text(body))
        _, empty = history_view([run], [])
        self.assertIn("No item details recorded", text(empty))

    def test_latest_twenty_runs_and_items_only(self):
        for n in range(22):
            run = f"run-{n:02}"
            self.db.execute("""INSERT INTO sync_runs
                            (id, started_at, finished_at, status, message)
                            VALUES (?, ?, ?, 'success', '')""",
                            [run, f"2026-12-{n + 1:02}T12:00:00", f"2026-12-{n + 1:02}T12:01:00"])
            self.db.start_item(run, "1")
        result = self.refresh(0, None, [], None, None, 0)
        self.assertEqual(len(result[14]["runs"]), 20)
        self.assertEqual(len(result[14]["items"]), 20)
        self.assertEqual(result[14]["runs"][0]["id"], "run-21")
        self.assertNotIn("run-00", [i["run_id"] for i in result[14]["items"]])

    def test_duration_and_running_fallback(self):
        self.assertEqual(duration("2026-12-21T12:00:00", "2026-12-21T13:02:03"), "1h 2m 3s")
        self.assertEqual(duration("2026-12-21T12:00:00", "2026-12-21T12:00:05"), "5s")
        self.assertEqual(duration(None, None), "—")
        self.assertEqual(duration("invalid", "invalid"), "—")
        self.assertEqual(duration("2026-12-21T12:00:00", None, True), "In progress")

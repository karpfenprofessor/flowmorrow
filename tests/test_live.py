"""Opt-in public endpoint integration test; never changes the app's local data."""

import os
from tempfile import TemporaryDirectory
import unittest

from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from flowmorrow.providers.ehyd import EhydClient


@unittest.skipUnless(os.environ.get("FLOWMORROW_LIVE_TESTS") == "1",
                     "Set FLOWMORROW_LIVE_TESTS=1 to download from public services")
class LiveEhydTests(unittest.TestCase):
    def test_complete_catchment_sync(self):
        with TemporaryDirectory(prefix="flowmorrow-live-", dir=os.environ.get("TEMP")) as directory:
            db = Database(directory)
            try:
                manager = SyncManager(db, EhydClient)
                manager.discover_now()
                self.assertEqual(db.enabled_ids(), [])
                manager.apply_selection([s["id"] for s in db.stations()])
                manager.sync_now()
                run = db.query("SELECT * FROM sync_runs")[0]
                self.assertEqual(run["status"], "success", run)
                self.assertGreaterEqual(len(db.stations()), 5)
                self.assertGreater(db.query("SELECT count(*) n FROM observations")[0]["n"], 1000)
                ids = {s["id"] for s in db.stations()}
                self.assertTrue({"212613", "212647", "212670", "212753", "212787"} <= ids)
                self.assertIn("212761", ids)  # Gailitz, a nested tributary basin.
                self.assertIn("213736", ids)  # Lower catchment beyond Federaun.
                self.assertIsNotNone(db.default_range()[1])
            finally:
                db.close()

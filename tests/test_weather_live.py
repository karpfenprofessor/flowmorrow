"""Opt-in GeoSphere integration: real catchments, recent and historical data."""

from datetime import date, timedelta
import os
from tempfile import TemporaryDirectory
import unittest

from flowmorrow.providers.geosphere import GeosphereClient, PRODUCTS, parse_history
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager


@unittest.skipUnless(os.environ.get("FLOWMORROW_LIVE_TESTS") == "1",
                     "Set FLOWMORROW_LIVE_TESTS=1 to query GeoSphere public services")
class LiveWeatherTests(unittest.TestCase):
    def test_catchment_discovery_and_sample_history_storage(self):
        """Bound downloads to seven days; never touch application data."""
        for river in ("gail", "isel"):
            with self.subTest(river=river), TemporaryDirectory(prefix="flowmorrow-weather-live-") as directory:
                client = GeosphereClient()
                db = Database(directory)
                try:
                    stations = client.discover(river)
                    self.assertTrue(stations)
                    db.save_stations(stations, river, kinds=["weather"])
                    # Prefer a complete combined history; otherwise an active station.
                    active = [s for s in stations if not s["closed"]]
                    self.assertTrue(active)
                    chosen = next((s for s in active if s["metadata"]["type"] == "COMBINED"), active[0])
                    products = client.series(chosen["id"])
                    self.assertEqual({s["source_parameter"] for s in products}, set(PRODUCTS))
                    end = date.fromisoformat(products[0]["end"]) - timedelta(days=2)
                    for product in products:
                        product["start"] = (end - timedelta(days=6)).isoformat()
                        product["end"] = end.isoformat()

                    # Exercise the production sync/archive/parser/import pipeline.
                    original_series = client.series
                    client.series = lambda sid: products if sid == chosen["id"] else original_series(sid)
                    manager = SyncManager(db, lambda: client)
                    manager.apply_selection([chosen["id"]], river)
                    manager.sync_now(river)
                    run = db.query("SELECT * FROM sync_runs")[0]
                    self.assertEqual(run["status"], "success", (
                        run, db.query("SELECT error FROM sync_items WHERE status='failed'")))
                    self.assertEqual(len(list(db.archives.glob("*.json"))), 1)
                    counts = db.query("""
                        SELECT s.parameter, count(*) FILTER (WHERE o.value IS NOT NULL) AS readings
                        FROM series s JOIN observations o ON o.series_id=s.id GROUP BY s.parameter
                    """)
                    print(f"\n{river}: {len(stations)} catalogue records; "
                          f"sample {chosen['name']} ({chosen['id']}), {products[0]['start']}–{end}: {counts}")
                    self.assertTrue(any(row["parameter"] == "precipitation" and row["readings"] > 0
                                        for row in counts))
                    self.assertTrue(db.query("SELECT 1 FROM observations WHERE quality_flag IS NOT NULL LIMIT 1"))

                    # Check historical precipitation from an active history only.
                    historical = GeosphereClient()
                    try:
                        sid = chosen["id"]
                        product = next(s for s in historical.series(sid) if s["source_parameter"] == "rr")
                        start = max(date(1965, 1, 1), date.fromisoformat(product["start"]))
                        product.update(start=start.isoformat(), end=(start + timedelta(days=6)).isoformat())
                        parsed = parse_history(historical.download(product), product)
                        self.assertEqual(len(parsed.observations), 7)
                        self.assertTrue(any(value is not None for _, value in parsed.observations))
                    finally:
                        historical.close()
                finally:
                    client.close()
                    db.close()

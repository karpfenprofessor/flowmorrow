"""Station-only discovery, provider isolation and river-scoped selections."""

from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from shapely.geometry import Point, Polygon

from flowmorrow.providers.catchment import CatchmentClient
from flowmorrow.providers.ehyd import BASIN_WFS, STATIONS, EhydClient, basin_geometry
from flowmorrow.rivers import RIVERS
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from helpers import FakeClient, station, weather_station


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(directory.name)
        self.addCleanup(self.db.close)
        self.client = FakeClient()
        self.manager = DiscoveryManager(self.db, lambda: self.client)

    def test_reload_keeps_selections_shared_records_and_readings(self):
        for river in RIVERS:
            self.manager.discover_now(river)
            self.db.apply_selection(["1"], river)
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('q', '1')")
        self.db.execute("INSERT INTO hourly_observations (series_id, observed_at, value) "
                        "VALUES ('q', '2024-01-01', 3)")
        self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.selected_station_ids("gail"), ["1"])
        self.assertEqual(self.db.selected_station_ids("isel"), ["1"])
        self.assertEqual(self.db.query("SELECT value FROM hourly_observations"), [{"value": 3}])
        self.assertEqual(self.db.query("SELECT count(*) AS n FROM stations"), [{"n": 2}])

    def test_discovery_never_lists_or_downloads_measurements(self):
        self.client.series = Mock(side_effect=AssertionError("measurement listing"))
        self.client.download = Mock(side_effect=AssertionError("measurement download"))
        self.manager.discover_now()
        self.client.series.assert_not_called()
        self.client.download.assert_not_called()
        self.assertEqual(self.db.query("SELECT status FROM discovery_runs"), [{"status": "success"}])
        self.assertFalse(self.db.query("SELECT * FROM hourly_series"))

    def test_failed_provider_keeps_its_memberships_and_selection(self):
        self.db.save_stations([station(), weather_station()])
        self.db.apply_selection(["1", "geosphere:1"])
        self.client.discover = lambda river: [station("2")]
        self.client.discovered_kinds = ["water"]
        self.client.discovery_errors = ["Weather discovery: offline"]
        self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.selected_station_ids(), ["geosphere:1"])
        self.assertEqual({s["id"] for s in self.db.catchment_stations()}, {"2", "geosphere:1"})
        self.assertEqual(self.db.query("SELECT status FROM discovery_runs"), [{"status": "partial"}])

    def test_closed_stations_are_hidden_without_purging_data_or_manual_links(self):
        self.db.save_stations([station()])
        self.db.execute("UPDATE river_stations SET manual=true")
        self.db.execute("INSERT INTO hourly_series (id, station_id) VALUES ('q', '1')")
        self.db.save_stations([], kinds=["water"], unavailable_ids=["1"])
        self.assertEqual(self.db.catchment_stations(), [])
        self.assertEqual(self.db.query("SELECT id FROM stations"), [{"id": "1"}])
        self.assertEqual(self.db.query("SELECT id FROM hourly_series"), [{"id": "q"}])
        self.assertEqual(len(self.db.query("SELECT * FROM river_stations")), 1)

    def test_provider_flags_do_not_hide_stations_and_reload_restores_availability(self):
        client = CatchmentClient()
        self.addCleanup(client.close)
        basin = Polygon([(12, 46), (14, 46), (14, 48), (12, 48)])
        features = [{
            "geometry": {"coordinates": coordinates},
            "properties": {"hzbnr": sid, "name": "Gauge", "aufgelassen": "2020"},
        } for sid, coordinates in (
            ("1", [13, 47]), ("2", [12, 47]), ("3", [15, 47]), ("4", []),
        )]
        weather = [weather_station(i)["metadata"] for i in (1, 2)]
        weather[0]["is_active"] = False
        del weather[1]["is_active"]
        self.db.save_stations([station(), weather_station()])
        self.db.apply_selection(["1", "geosphere:1"])
        self.db.execute("UPDATE stations SET closed=true, catalog_available=false")
        self.db.execute("""
            INSERT INTO discovery_runs
                (id, started_at, status, river_id, catalog_version)
            VALUES ('previous', '2024-01-01', 'success', 'gail', 4)
        """)
        with (patch.object(client, "catchment", return_value=basin),
              patch.object(client, "get", return_value=Mock(json=lambda: {
                  "features": features, "numberMatched": len(features),
              })),
              patch.object(client.weather, "metadata", return_value={"stations": weather})):
            manager = DiscoveryManager(self.db, CatchmentClient)
            with patch.object(manager, "client_factory", return_value=client):
                self.assertTrue(manager._begin_discovery("gail", background=False, automatic=True))
        self.assertEqual({s["id"] for s in self.db.catchment_stations()},
                         {"1", "2", "geosphere:1", "geosphere:2"})
        self.assertEqual(self.db.selected_station_ids(), ["1", "geosphere:1"])
        self.assertEqual(self.db.query("SELECT closed, catalog_available FROM stations"),
                         [{"closed": False, "catalog_available": True}] * 4)
        self.assertEqual(self.db.query(
            "SELECT json_extract_string(metadata, '$.aufgelassen') AS flag FROM stations WHERE id='1'"
        ), [{"flag": "2020"}])
        self.assertEqual(client.unavailable_station_ids, [])

    def test_failed_discovery_does_not_reset_catalogue(self):
        self.manager.discover_now()
        self.db.apply_selection(["1"])
        self.client.discover = Mock(side_effect=ValueError("offline"))
        self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.selected_station_ids(), ["1"])
        self.assertEqual(len(self.db.catchment_stations()), 2)
        self.assertFalse(self.manager.busy)

    def test_background_guard_captures_original_river(self):
        entered, release = Event(), Event()
        def held(river):
            entered.set()
            release.wait(5)
            return [station()]
        self.client.discover = held
        self.manager.start_discovery("isel")
        self.assertTrue(entered.wait(5))
        try:
            self.assertFalse(self.manager.start_discovery("gail"))
        finally:
            release.set()
            # Acquiring the guard waits for the worker's commit and release.
            self.assertTrue(self.manager.guard.acquire(timeout=5))
            self.manager.guard.release()
        self.assertEqual([s["id"] for s in self.db.catchment_stations("isel")], ["1"])
        self.assertEqual(self.db.catchment_stations("gail"), [])

    def test_partial_catchment_client_failure_returns_other_provider(self):
        client = CatchmentClient()
        self.addCleanup(client.close)
        with (patch.object(client, "catchment", return_value=object()),
              patch.object(EhydClient, "discover", return_value=[station()]),
              patch.object(client.weather, "discover", side_effect=ValueError("offline"))):
            self.assertEqual(client.discover(), [station()])
        self.assertEqual(client.discovered_kinds, ["water"])
        self.assertIn("offline", client.discovery_errors[0])

    def test_each_basin_is_requested_and_station_metadata_spatially_filtered(self):
        body = b"""<root xmlns:gml="http://www.opengis.net/gml/3.2">
        <gml:PolygonPatch><gml:exterior><gml:LinearRing><gml:posList>
        46 12 46 14 48 14 48 12 46 12
        </gml:posList></gml:LinearRing></gml:exterior></gml:PolygonPatch></root>"""
        self.assertTrue(basin_geometry(body).covers(Point(13, 47)))
        for river in RIVERS.values():
            client = EhydClient()
            self.addCleanup(client.close)
            calls = []
            def serve(url, **kwargs):
                calls.append((url, kwargs))
                if url == BASIN_WFS:
                    return Mock(content=body)
                self.assertEqual(url, STATIONS)
                features = [{
                    "geometry": {"coordinates": [lon, 47]},
                    "properties": {"hzbnr": str(lon), "name": "Gauge"},
                } for lon in (13, 15)]
                return Mock(json=lambda: {"features": features, "numberMatched": 2})
            with patch.object(client, "get", side_effect=serve):
                self.assertEqual([s["id"] for s in client.discover(river.id)], ["13"])
            self.assertIn(river.basin_id, calls[0][1]["params"]["filter"])

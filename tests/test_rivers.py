"""Offline multi-river isolation, migration and callback regression tests."""

from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.app.views import station_map
from flowmorrow.providers.ehyd import BASIN_WFS, STATIONS, EhydClient, parse_csv
from flowmorrow.rivers import RIVERS
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_history import FakeClient, csv_body, series, station


class RiverTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.client = FakeClient()
        self.client.discover = Mock(side_effect=lambda river: (
            [station("1"), station("2")] if river == "gail"
            else [station("1"), station("3")]))
        self.manager = SyncManager(self.db, lambda: self.client)
        self.manager.discover_now("gail")
        self.manager.discover_now("isel")

    def import_station(self, sid, river):
        descriptor = series(sid)
        self.db.save_series(sid, [descriptor])
        run = self.db.start_run(river)
        archive = self.db.archives / f"{sid}-discharge-daily-{'a' * 64}.csv"
        body = csv_body(station=sid)
        archive.write_bytes(body)
        self.db.import_values(descriptor, parse_csv(body, sid, "m³/s"),
                              run, archive, "a" * 64)
        return archive

    def refresh(self, river, previous_history=None, previous_latest=None):
        app = create_app(self.db, self.manager)
        callback = next(value["callback"].__wrapped__
                        for key, value in app.callback_map.items()
                        if "sync-details.children" in key)
        return callback(0, None, river, [], previous_latest, None, 0, previous_history)

    def test_shared_station_and_independent_persisted_selections(self):
        self.manager.apply_selection(["1", "2"], "gail")
        self.manager.apply_selection(["3"], "isel")
        self.assertEqual(self.db.enabled_ids("gail"), ["1", "2"])
        self.assertEqual(self.db.enabled_ids("isel"), ["3"])
        self.assertEqual(len(self.db.query("SELECT * FROM stations")), 3)
        self.assertEqual(len(self.db.query("SELECT * FROM river_stations")), 4)
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.enabled_ids("gail"), ["1", "2"])
        self.assertEqual(self.db.enabled_ids("isel"), ["3"])

    def test_sync_uses_active_river_and_reuses_shared_measurements(self):
        self.manager.apply_selection(["1"], "gail")
        self.manager.sync_now("gail")
        self.assertEqual(self.db.enabled_ids("isel"), [])
        self.assertEqual(self.db.default_range("isel")[1], "2023-12-31")
        self.manager.apply_selection(["1"], "isel")
        self.manager.sync_now("isel")
        self.assertEqual(len(self.db.query("SELECT * FROM series")), 1)
        self.assertEqual(len(self.db.query("SELECT * FROM observations")), 4)
        self.assertEqual(len(list(self.db.archives.glob("*.csv"))), 1)
        self.assertEqual({r["river_id"] for r in self.db.query("SELECT * FROM sync_runs")},
                         {"gail", "isel"})
        self.assertEqual(self.db.chart_series(["2"], "discharge", "2023-01-01",
                                              "2023-12-31", "isel"), [])

    def test_discovery_reconciles_only_its_memberships_and_keeps_orphans(self):
        archive = self.import_station("2", "gail")
        self.db.save_stations([station("1")], "gail")
        self.assertEqual([s["id"] for s in self.db.stations("isel")], ["1", "3"])
        self.assertEqual([s["id"] for s in self.db.stations("gail")], ["1"])
        self.assertTrue(self.db.query("SELECT catalog_available FROM stations WHERE id='2'")[0]["catalog_available"])
        self.assertTrue(archive.exists())
        self.assertEqual(len(self.db.query("SELECT * FROM observations")), 4)
        with self.assertRaises(ValueError):
            self.db.save_stations([], "isel")
        self.assertEqual(len(self.db.stations("isel")), 2)

    def test_reload_preserves_other_river_and_all_shared_data(self):
        shared = self.import_station("1", "gail")
        exclusive = self.import_station("2", "gail")
        self.manager.apply_selection(["1"], "isel")
        self.manager.apply_selection(["2"], "gail")
        isel_logs = self.db.query("SELECT * FROM discovery_runs WHERE river_id='isel'")
        self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.enabled_ids("gail"), [])
        self.assertEqual(self.db.enabled_ids("isel"), ["1"])
        self.assertTrue(shared.exists() and exclusive.exists())
        self.assertEqual(len(self.db.query("SELECT * FROM observations")), 8)
        self.assertEqual(len(self.db.query("SELECT * FROM sync_runs")), 2)
        self.assertEqual(self.db.query("SELECT * FROM discovery_runs WHERE river_id='isel'"), isel_logs)

    def test_manual_links_survive_discovery_and_reload(self):
        self.db.execute("""INSERT INTO river_stations
                        VALUES ('gail', '3', true, false, true)""")
        self.manager.discover_now("gail")
        self.assertIn("3", [s["id"] for s in self.db.stations("gail")])
        self.assertEqual(self.db.enabled_ids("gail"), ["3"])
        self.manager.reload_stations("gail", background=False)
        self.assertIn("3", [s["id"] for s in self.db.stations("gail")])
        self.assertEqual(self.db.enabled_ids("gail"), [])

    def test_clear_retains_shared_data_and_other_river_history(self):
        shared = self.import_station("1", "isel")
        exclusive = self.import_station("2", "gail")
        other = self.import_station("3", "isel")
        self.manager.apply_selection(["1", "2"], "gail")
        result = self.manager.clear_data("gail")
        self.assertEqual(result, {"cleared": 1, "shared_retained": 1})
        self.assertTrue(shared.exists() and other.exists())
        self.assertFalse(exclusive.exists())
        self.assertEqual(len(self.db.query("SELECT * FROM observations")), 8)
        self.assertEqual(self.db.enabled_ids("gail"), ["1", "2"])
        self.assertEqual({r["river_id"] for r in self.db.query("SELECT * FROM sync_runs")}, {"isel"})
        self.assertEqual(self.db.query("SELECT last_success FROM series WHERE station_id='2'"),
                         [{"last_success": None}])

    def test_failed_clear_rolls_back_database_and_archives(self):
        archive = self.import_station("2", "gail")
        connection = self.db.connection
        with patch.object(self.db, "connection", wraps=connection) as con:
            def execute(sql, params=None):
                if "DELETE FROM observations" in sql:
                    raise ValueError("simulated failure")
                return connection.execute(sql, params or [])
            con.execute.side_effect = execute
            with self.assertRaises(ValueError):
                self.manager.clear_data("gail")
        self.assertTrue(archive.exists())
        self.assertEqual(len(self.db.query("SELECT * FROM observations")), 4)
        self.assertFalse(self.manager.busy)

    def test_history_and_equal_latest_dates_are_scoped_to_river(self):
        self.import_station("1", "gail")
        self.import_station("3", "isel")
        gail = self.refresh("gail")
        isel = self.refresh("isel", gail[15], gail[3])
        self.assertEqual(isel[3], {"river": "isel", "latest": "2023-12-31"})
        self.assertEqual({r["river_id"] for r in isel[15]["runs"]}, {"isel"})
        self.assertEqual({s["id"] for s in isel[0]}, {"1", "3"})
        self.assertIsNot(isel[4], no_update)

    def test_stale_selection_events_cannot_change_other_river(self):
        self.manager.apply_selection(["1"], "isel")
        app = create_app(self.db, self.manager)
        callback = app.callback_map["selection-status.children"]["callback"].__wrapped__
        stations = self.db.stations("isel")
        rows = [{"id": "isel:1"}, {"id": "isel:3"}]
        self.assertIs(callback(["gail:1"], stations, "isel", rows), no_update)
        self.assertIs(callback([], self.db.stations("gail"), "isel", rows), no_update)
        self.assertIs(callback([], stations, "isel", [{"id": "gail:1"}]), no_update)
        self.assertEqual(self.db.enabled_ids("isel"), ["1"])
        self.assertEqual(callback([], stations, "isel", rows), "")
        self.assertEqual(self.db.enabled_ids("isel"), [])

    def test_confirmation_captures_original_river_and_reports_shared_retention(self):
        app = create_app(self.db, self.manager)
        callback = next(value["callback"].__wrapped__
                        for key, value in app.callback_map.items()
                        if "pending-action.data" in key)
        context = Mock(triggered_id="clear-data")
        with patch("flowmorrow.app.ctx", context):
            pending = callback("gail", 0, 0, 1, 0, 0, None)[3]
        self.assertEqual(pending, {"kind": "clear", "river": "gail"})
        context.triggered_id = "data-confirm"
        context.triggered = [{"prop_id": "data-confirm.submit_n_clicks"}]
        with patch("flowmorrow.app.ctx", context):
            result = callback("isel", 0, 0, 1, 1, 0, pending)
        self.assertIn("Gail: cleared data for 1 exclusive stations", result[4])
        self.assertIn("retained data for 1 shared stations", result[4])

    def test_background_worker_captures_river_and_keeps_single_worker_guard(self):
        entered, release = Event(), Event()
        self.manager.apply_selection(["1"], "isel")
        def download(descriptor):
            entered.set()
            release.wait(10)
            return csv_body()
        self.client.download = download
        try:
            self.assertTrue(self.manager.start("isel"))
            self.assertTrue(entered.wait(5))
            self.assertFalse(self.manager.start("gail"))
            self.assertFalse(self.manager.start_discovery("gail"))
            with self.assertRaises(RuntimeError):
                self.manager.clear_data("gail")
        finally:
            release.set()
            self.assertTrue(self.manager.guard.acquire(timeout=10))
            self.manager.guard.release()
        self.assertEqual(self.db.query("SELECT river_id FROM sync_runs"),
                         [{"river_id": "isel"}])

    def test_legacy_migration_preserves_choices_measurements_csvs_and_logs_once(self):
        archive = self.import_station("1", "gail")
        self.db.execute("ALTER TABLE stations ADD COLUMN basin_id VARCHAR DEFAULT '901870010'")
        self.db.execute("ALTER TABLE stations ADD COLUMN sync_enabled BOOLEAN DEFAULT false")
        self.db.execute("UPDATE stations SET sync_enabled=true WHERE id='1'")
        self.db.execute("DROP TABLE river_stations")
        self.db.execute("DROP TABLE rivers")
        self.db.execute("ALTER TABLE sync_runs DROP COLUMN river_id")
        self.db.execute("ALTER TABLE discovery_runs DROP COLUMN river_id")
        self.db.close()
        for _ in range(2):
            self.db = Database(self.temp.name)
            self.addCleanup(self.db.close)
            self.assertEqual(self.db.enabled_ids("gail"), ["1"])
            self.assertEqual(self.db.stations("isel"), [])
            self.assertEqual(len(self.db.stations("gail")), 3)
            self.assertTrue(archive.exists())
            self.assertEqual(len(self.db.query("SELECT * FROM observations")), 4)
            self.assertEqual(self.db.query("SELECT river_id FROM sync_runs"), [{"river_id": "gail"}])
            self.assertEqual(len(self.db.query("SELECT * FROM discovery_runs")), 2)
            self.db.close()

    def test_unsupported_river_and_cross_river_ids_rejected(self):
        with self.assertRaises(ValueError):
            self.manager.apply_selection(["2"], "isel")
        for action in (self.manager.clear_data, self.manager.reload_stations,
                       self.manager.start, self.manager.start_discovery,
                       self.db.reset_catchment):
            with self.assertRaises(ValueError):
                action("unknown")
        self.assertFalse(self.manager.busy)
        self.assertEqual(len(self.db.query("SELECT * FROM river_stations")), 4)

    def test_map_configuration_changes_with_river(self):
        gail = station_map([], [], "gail")
        isel = station_map([], [], "isel")
        self.assertNotEqual(gail.layout.map.center, isel.layout.map.center)
        self.assertEqual(isel.layout.uirevision, "isel-map")


class DiscoveryContractTests(unittest.TestCase):
    def test_each_configured_basin_id_is_requested_and_spatially_filtered(self):
        polygon = b"""<root xmlns:gml="http://www.opengis.net/gml/3.2">
        <gml:PolygonPatch><gml:exterior><gml:LinearRing><gml:posList>
        46 12 46 14 48 14 48 12 46 12
        </gml:posList></gml:LinearRing></gml:exterior></gml:PolygonPatch></root>"""
        for river in RIVERS.values():
            with self.subTest(river=river.id):
                client = EhydClient()
                self.addCleanup(client.close)
                features = [
                    {"geometry": {"coordinates": [13, 47]},
                     "properties": {"hzbnr": 1, "name": "Inside", "gewaesser": "Tributary"}},
                    {"geometry": {"coordinates": [15, 47]},
                     "properties": {"hzbnr": 2, "name": "Outside"}},
                ]
                def get(url, **kwargs):
                    if url == BASIN_WFS:
                        self.assertIn(f"<fes:Literal>{river.basin_id}</fes:Literal>",
                                      kwargs["params"]["filter"])
                        return Mock(content=polygon)
                    self.assertEqual(url, STATIONS)
                    return Mock(json=Mock(return_value={"features": features, "numberMatched": 2}))
                with patch.object(client, "get", side_effect=get):
                    stations = client.discover(river.id)
                self.assertEqual([s["id"] for s in stations], ["1"])
                self.assertNotIn("basin_id", stations[0])


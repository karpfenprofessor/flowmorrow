"""Catchment map, table selection and stale river-callback regression tests."""

from tempfile import TemporaryDirectory
import unittest

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from helpers import callback, find, station, weather_station


class CatchmentAreaTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(directory.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), station("2"), weather_station()])
        self.db.save_stations([station("1"), station("3")], "isel")
        self.app = create_app(self.db)

    def rows(self, kind="water", river="gail"):
        return callback(self.app, f"catchment-area-{kind}-stations-table.data")([], river)[0]

    def test_lamah_status_and_match_details_are_inside_collapsed_logs(self):
        for suffix, basin_type in (("-a", "A"), ("", "B")):
            prefix = f"catchment-area-lamah{suffix}"
            log = find(self.app.layout, f"{prefix}-log")
            self.assertFalse(log.open)
            self.assertEqual(log.children[0].children, f"LamaH {basin_type} log")
            self.assertIsNotNone(find(log, f"{prefix}-status"))
            self.assertIsNotNone(find(log, f"{prefix}-matches"))

    def test_catalogues_collapsed_and_station_metadata_visible_without_readings(self):
        for kind in ("water", "weather"):
            panel = find(self.app.layout, f"catchment-area-{kind}-stations-panel")
            self.assertFalse(panel.open)
            table = find(self.app.layout, f"catchment-area-{kind}-stations-table")
            self.assertEqual(table.row_selectable, "multi")
        self.assertEqual([r["station_id"] for r in self.rows()], ["1", "2"])
        self.assertEqual(self.rows()[0]["downloaded_measurements"], "None imported")

    def test_one_selection_is_shared_with_forecasts_and_preparation(self):
        self.db.execute("UPDATE stations SET lamah_id=10 WHERE id='1'")
        save = callback(self.app, "catchment-area-water-selection-status.children")
        self.assertEqual(save(["gail:1"], "gail", self.rows()), "")
        save_weather = callback(self.app, "catchment-area-weather-selection-status.children")
        self.assertEqual(save_weather(["gail:geosphere:1"], "gail", self.rows("weather")), "")
        self.assertEqual(self.db.selected_station_ids(), ["1", "geosphere:1"])
        self.assertEqual({s["id"] for s in self.db.selected_stations()}, {"1", "geosphere:1"})
        table = callback(self.app, "catchment-area-water-stations-table.data")
        self.assertEqual(table([], "gail")[1], ["gail:1"])
        self.assertEqual(self.db.selected_station_ids("isel"), [])

    def test_stale_cross_river_or_invalid_selections_are_ignored(self):
        save = callback(self.app, "catchment-area-water-selection-status.children")
        self.assertIs(save(["gail:1"], "isel", self.rows()), no_update)
        self.assertIs(save(["isel:1"], "gail", self.rows()), no_update)
        self.assertIs(save(["gail:unknown"], "gail", self.rows()), no_update)
        self.assertIs(save([], "gail", self.rows()), no_update)
        self.assertEqual(self.db.selected_station_ids(), [])

    def test_water_stations_without_lamah_id_have_locked_selection(self):
        self.db.execute("UPDATE stations SET lamah_id=20 WHERE id='2'")
        save = callback(self.app, "catchment-area-water-selection-status.children")
        rows = self.rows()
        self.assertIs(save(["gail:1"], "gail", rows), no_update)
        self.assertEqual(self.db.selected_station_ids(), [])
        self.db.apply_selection(["1"])
        self.assertIs(save([], "gail", rows), no_update)
        self.assertEqual(self.db.selected_station_ids(), ["1"])
        self.assertEqual(save(["gail:1", "gail:2"], "gail", rows), "")
        self.assertEqual(self.db.selected_station_ids(), ["1", "2"])
        self.assertIs(save(["gail:2"], "gail", rows), no_update)
        self.assertEqual(self.db.selected_station_ids(), ["1", "2"])
        selected = callback(self.app, "catchment-area-water-stations-table.data")([], "gail")[1]
        self.assertEqual(selected, ["gail:1", "gail:2"])

    def test_coverage_uses_lamah_inventory_without_api(self):
        self.db.execute("INSERT INTO lamah_gauges VALUES (10, '1')")
        self.db.execute("INSERT INTO lamah_import_runs (id, river_id, status, finished_at) "
                        "VALUES ('run', 'gail', 'success', '2024-01-01')")
        self.db.execute("""
            INSERT INTO lamah_import_files
                (run_id, gauge_id, kind, valid_first_at, valid_last_at, valid_count)
            VALUES ('run', 10, 'discharge', '2024-01-01', '2024-01-01 02:00:00', 2)
        """)
        row = self.rows()[0]
        self.assertIn("3 expected", row["measurement_completeness"])
        self.assertIn("1 missing", row["measurement_completeness"])

    def test_water_table_shows_lamah_fields_and_defaults_to_lamah_id_order(self):
        self.db.execute("UPDATE stations SET lamah_id=10, lamah_order=2, "
                        "lamah_downstream_station_id='2' WHERE id='1'")
        self.db.execute("UPDATE stations SET lamah_id=20, lamah_order=1 WHERE id='2'")
        self.db.apply_selection(["1"])
        table = callback(self.app, "catchment-area-water-stations-table.data")
        rows, selected, indices = table([], "gail", None, {"river": "gail", "clicks": 1})
        self.assertEqual([row["station_id"] for row in rows], ["1", "2"])
        self.assertEqual([(row["lamah_id"], row["lamah_downstream"]) for row in rows],
                         [(10, "Station 2 · LamaH ID 20"), (20, "—")])
        self.assertEqual(selected, ["gail:1"])
        self.assertEqual(indices, [0])
        # Stations without a LamaH ID follow matched stations.
        self.db.execute("UPDATE stations SET lamah_id=NULL WHERE id='1'")
        self.assertEqual([row["station_id"] for row in table([], "gail")[0]], ["2", "1"])
        # Downstream stations resolve across rivers even without their own LamaH ID.
        self.db.execute("UPDATE stations SET lamah_downstream_station_id='3' WHERE id='1'")
        rows = table([], "gail")[0]
        self.assertEqual(next(r["lamah_downstream"] for r in rows
                              if r["station_id"] == "1"), "Station 3")
        self.db.execute("UPDATE stations SET lamah_id=30 WHERE id='3'")
        rows = table([], "gail")[0]
        self.assertEqual(next(r["lamah_downstream"] for r in rows
                              if r["station_id"] == "1"), "Station 3 · LamaH ID 30")
        water = find(self.app.layout, "catchment-area-water-stations-table")
        weather = find(self.app.layout, "catchment-area-weather-stations-table")
        self.assertIn("lamah_downstream", [column["id"] for column in water.columns])
        self.assertNotIn("lamah_order", [column["id"] for column in water.columns])
        self.assertNotIn("lamah_downstream", [column["id"] for column in weather.columns])

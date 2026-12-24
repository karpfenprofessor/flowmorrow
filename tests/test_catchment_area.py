"""Offline contracts for the read-only Catchment Area water station catalogue."""

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from test_app import find
from test_history import station
from test_hourly import callback, weather_station


class CatchmentAreaTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([
            station("1"), station("2"), weather_station(9),
        ], "gail")
        self.db.save_stations([station("1"), station("3")], "isel")
        self.db.apply_hourly_selection(["1"], "gail", kind="water")
        self.db.execute("""
            INSERT INTO hourly_series
                (id, station_id, parameter, unit, source_path, last_success, time_basis)
            VALUES ('1:discharge:hourly', '1', 'discharge', 'm³/s',
                    'data/hourly/extracted/1-discharge-hourly.csv',
                    '2023-01-02T00:00:00', 'UTC')
        """)
        self.db.execute("""
            INSERT INTO hourly_observations (series_id, observed_at, value)
            VALUES ('1:discharge:hourly', TIMESTAMP '2023-01-01 00:00:00', 1.5),
                   ('1:discharge:hourly', TIMESTAMP '2023-01-01 03:00:00', 2.5)
        """)
        self.app = create_app(self.db)

    def rows(self, river="gail"):
        return callback(self.app, "catchment-area-water-stations-table.data")(
            [], river, None, None)

    def test_reload_panel_precedes_table_and_preserves_daily_panel(self):
        tabs = find(self.app.layout, "historical-tabs").children
        daily, _, catchment = tabs
        main = catchment.children[0]
        panel = main.children[0]
        original = find(daily, "refresh-stations")
        copied = find(panel, "catchment-area-refresh-stations")
        self.assertEqual(copied.children, original.children)
        self.assertEqual(copied.className, original.className)
        self.assertIsNotNone(find(main.children[1], "catchment-area-water-stations-table"))
        log = find(panel, "catchment-area-discovery-log-panel")
        self.assertTrue(log.hidden)
        self.assertFalse(log.open)

        def ids(component):
            result = [component.id] if getattr(component, "id", None) else []
            children = getattr(component, "children", [])
            if not isinstance(children, (list, tuple)):
                children = [children]
            for child in children:
                result.extend(ids(child))
            return result

        component_ids = ids(self.app.layout)
        self.assertEqual(len(component_ids), len(set(component_ids)))

    def test_reload_uses_shared_confirmation_and_captured_river(self):
        actions = callback(self.app, "pending-action.data")
        context = Mock(triggered_id="catchment-area-refresh-stations")
        with patch("flowmorrow.app.ctx", context):
            result = actions("gail", 0, 0, 0, 0, None, 1)
        self.assertTrue(result[1])
        self.assertIn("Gail", result[2])
        pending = result[3]
        self.assertEqual(pending, {"kind": "reload", "river": "gail"})
        context.triggered_id = "data-confirm"
        manager = self.app.flowmorrow_sync
        with patch("flowmorrow.app.ctx", context), patch.object(manager, "reload_stations") as reload:
            context.triggered = [{"prop_id": "data-confirm.cancel_n_clicks"}]
            self.assertIsNone(actions("isel", 0, 0, 0, 1, pending, 1)[3])
            reload.assert_not_called()
            context.triggered = [{"prop_id": "data-confirm.submit_n_clicks"}]
            actions("isel", 0, 0, 1, 0, pending, 1)
            reload.assert_called_once_with("gail")

    def test_reload_progress_mirrors_shared_log_and_busy_state(self):
        progress = callback(self.app, "catchment-area-refresh-stations.disabled")
        for state in (
            (True, "Discovery running", "Querying stations", True, False, "run-1"),
            (False, "Discovery success", "Finished", no_update, False, no_update),
            (False, "Not discovered", "", False, True, "no-discovery"),
        ):
            self.assertEqual(progress(*state), state)

    def test_reload_click_is_wired_through_dash_request(self):
        key, entry = next((key, entry) for key, entry in self.app.callback_map.items()
                          if "pending-action.data" in key)
        values = {"river-selector": "gail", "pending-action": None,
                  "catchment-area-refresh-stations": 1}
        response = self.app.server.test_client().post("/_dash-update-component", json={
            "output": key,
            "outputs": [{"id": output.component_id, "property": output.component_property}
                        for output in entry["output"]],
            "inputs": [{**item, "value": values.get(item["id"], 0)}
                       for item in entry["inputs"]],
            "state": [{**item, "value": values[item["id"]]} for item in entry["state"]],
            "changedPropIds": ["catchment-area-refresh-stations.n_clicks"],
        })
        self.assertEqual(response.status_code, 200)
        result = response.get_json()["response"]
        self.assertTrue(result["data-confirm"]["displayed"])
        self.assertEqual(result["pending-action"]["data"], {"kind": "reload", "river": "gail"})

    def test_catchment_reload_reopens_discovery_log_and_disables_both_buttons(self):
        self.db.execute("""
            INSERT INTO discovery_runs (id, river_id, started_at, status, message)
            VALUES ('catchment-reload', 'gail', '2023-01-01T00:00:00',
                    'success', 'Finished')
        """)
        refresh = callback(self.app, "sync-poll.disabled")
        manager = self.app.flowmorrow_sync
        manager.guard.acquire()
        try:
            result = refresh(0, None, "gail", [], None, None, 0, None, 1)
        finally:
            manager.guard.release()
        self.assertTrue(result[7])
        self.assertTrue(result[9])
        self.assertEqual(result[11], "catchment-reload")
        self.assertIs(refresh(0, None, "gail", [], None, "catchment-reload",
                              0, None, 1)[9], no_update)

    def test_table_matches_hourly_water_catalogue_layout_without_checkboxes(self):
        catchment = find(self.app.layout, "catchment-area-water-stations-table")
        hourly = find(self.app.layout, "hourly-water-stations-table")
        self.assertEqual(catchment.columns, hourly.columns)
        self.assertEqual(catchment.style_cell, hourly.style_cell)
        self.assertEqual(catchment.style_header, hourly.style_header)
        self.assertEqual(catchment.style_table, hourly.style_table)
        self.assertEqual(catchment.style_cell_conditional, hourly.style_cell_conditional)
        self.assertEqual(catchment.tooltip_header, hourly.tooltip_header)
        self.assertFalse(catchment.row_selectable)
        self.assertEqual(hourly.row_selectable, "multi")
        self.assertIsNone(find(self.app.layout, "catchment-area-weather-stations-table"))

    def test_table_shows_the_same_water_rows_and_hourly_coverage_as_hourly(self):
        hourly_rows = callback(self.app, "hourly-water-stations-table.data")(
            [], "gail", None, None)[0]
        rows = self.rows()
        self.assertEqual(rows, hourly_rows)
        self.assertEqual([row["name"] for row in rows], ["Station 1", "Station 2"])
        self.assertEqual(rows[0]["measurements"], "discharge (hourly)")
        self.assertIn("4 expected · 2 missing (50.0%)", rows[0]["measurement_completeness"])
        self.assertEqual(rows[1]["measurements"], "No imported hourly data")
        self.assertEqual(rows[1]["downloaded_measurements"], "None imported")

    def test_table_follows_river_changes_and_stays_read_only(self):
        self.assertEqual({row["station_id"] for row in self.rows()}, {"1", "2"})
        self.assertEqual({row["station_id"] for row in self.rows("isel")}, {"1", "3"})
        self.db.apply_hourly_selection(["1", "2"], "gail", kind="water")
        self.assertEqual({row["station_id"] for row in self.rows()}, {"1", "2"})
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["1", "2"])
        entry = self.app.callback_map["catchment-area-water-stations-table.data"]
        self.assertEqual({item["id"] for item in entry["inputs"]}, {
            "stations-data", "river-selector", "hourly-import-result",
            "hourly-weather-result",
        })
        self.assertFalse(any("catchment-area-water-stations-table.selected_row_ids" in key
                             for key in self.app.callback_map))


if __name__ == "__main__":
    unittest.main()

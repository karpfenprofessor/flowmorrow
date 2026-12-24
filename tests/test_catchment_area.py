"""Offline contracts for Catchment Area station catalogues and saved selections."""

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
            [], river, None, None)[0]

    def entry(self, output):
        return next(entry for key, entry in self.app.callback_map.items() if output in key)

    def test_reload_panel_precedes_table_and_preserves_daily_panel(self):
        tabs = find(self.app.layout, "historical-tabs").children
        daily, _, catchment = tabs
        main = catchment.children[0]
        panel = main.children[0]
        original = find(daily, "refresh-stations")
        copied = find(panel, "catchment-area-refresh-stations")
        self.assertEqual(copied.children, original.children)
        self.assertEqual(copied.className, original.className)
        self.assertIsNotNone(find(main.children[1], "catchment-area-station-map"))
        self.assertIn("Change selections in the station tables below.",
                      main.children[1].children[1].children)
        for component, kind in zip(main.children[2:], ("water", "weather"), strict=True):
            self.assertEqual(component.id, f"catchment-area-{kind}-stations-panel")
            self.assertEqual(component.to_plotly_json()["type"], "Details")
            self.assertFalse(component.open)
            self.assertEqual(component.children[0].to_plotly_json()["type"], "Summary")
            self.assertEqual(component.children[0].children.children,
                             f"{kind.title()} Stations in the Catchment Area")
            self.assertIsNotNone(find(component, f"catchment-area-{kind}-stations-table"))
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

    def test_tables_match_hourly_catalogue_layout_and_checkboxes(self):
        for kind in ("water", "weather"):
            catchment = find(self.app.layout, f"catchment-area-{kind}-stations-table")
            hourly = find(self.app.layout, f"hourly-{kind}-stations-table")
            self.assertEqual(catchment.columns, hourly.columns)
            self.assertEqual(catchment.style_cell, hourly.style_cell)
            self.assertEqual(catchment.style_header, hourly.style_header)
            self.assertEqual(catchment.style_table, hourly.style_table)
            self.assertEqual(catchment.style_cell_conditional, hourly.style_cell_conditional)
            self.assertEqual(catchment.tooltip_header, hourly.tooltip_header)
            self.assertEqual(catchment.row_selectable, "multi")
            self.assertEqual(hourly.row_selectable, "multi")

    def test_weather_rows_match_hourly_coverage_and_follow_river_changes(self):
        update_weather = callback(self.app, "catchment-area-weather-stations-table.data")
        rows = update_weather([], "gail")[0]
        self.assertEqual([row["name"] for row in rows], ["Weather 9"])
        self.assertEqual(rows[0]["measurements"], "No imported hourly data")
        self.db.execute("""
            INSERT INTO hourly_series (id, station_id, parameter, unit, time_basis)
            VALUES ('weather-9', 'geosphere:9', 'precipitation', 'mm', 'UTC')
        """)
        self.db.execute("""
            INSERT INTO hourly_observations (series_id, observed_at, value)
            VALUES ('weather-9', TIMESTAMP '2023-01-01 00:00:00', 0),
                   ('weather-9', TIMESTAMP '2023-01-01 02:00:00', 1)
        """)
        rows = update_weather([], "gail", None, {"status": "success"})[0]
        hourly = callback(self.app, "hourly-water-stations-table.data")([], "gail")[3]
        self.assertEqual(rows, hourly)
        self.assertIn("3 expected · 1 missing (33.3%)", rows[0]["measurement_completeness"])
        self.assertEqual(update_weather([], "isel"), ([], [], []))
        self.db.save_stations([weather_station(10)], "isel")
        self.assertEqual([row["station_id"] for row in update_weather([], "isel")[0]], ["10"])
        self.assertEqual([row["station_id"] for row in update_weather([], "gail")[0]], ["9"])
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["1"])
        entry = self.entry("catchment-area-weather-stations-table.data")
        self.assertEqual({item["id"] for item in entry["inputs"]}, {
            "stations-data", "river-selector", "hourly-import-result", "hourly-weather-result",
            "historical-tabs",
        })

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

    def test_table_follows_river_changes_and_saved_selection(self):
        self.assertEqual({row["station_id"] for row in self.rows()}, {"1", "2"})
        self.assertEqual({row["station_id"] for row in self.rows("isel")}, {"1", "3"})
        self.db.apply_hourly_selection(["1", "2"], "gail", kind="water")
        self.assertEqual({row["station_id"] for row in self.rows()}, {"1", "2"})
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["1", "2"])
        entry = self.entry("catchment-area-water-stations-table.data")
        self.assertEqual({item["id"] for item in entry["inputs"]}, {
            "stations-data", "river-selector", "hourly-import-result",
            "hourly-weather-result", "historical-tabs",
        })
        rows, selected, indices = callback(self.app, "catchment-area-water-stations-table.data")(
            [], "gail")
        self.assertEqual(selected, ["gail:1", "gail:2"])
        self.assertEqual(indices, [0, 1])

    def test_map_reads_saved_hourly_selections_for_each_river(self):
        update_map = callback(self.app, "catchment-area-station-map.figure")
        for river in ("gail", "isel"):
            figure = update_map([], river)
            self.assertEqual(figure.layout.uirevision, f"{river}-map")
            expected = {"1", "2", "geosphere:9"} if river == "gail" else {"1", "3"}
            self.assertEqual({sid for trace in figure.data for sid in trace.customdata}, expected)
            if river == "gail":
                weather = next(trace for trace in figure.data if "geosphere:9" in trace.customdata)
                self.assertEqual(weather.marker.color, "#dc2626")
        self.db.apply_hourly_selection(["2"], "gail", kind="water")
        self.db.apply_hourly_selection(["geosphere:9"], "gail", kind="weather")
        figure = update_map([], "gail")
        traces = {tuple(trace.customdata): trace for trace in figure.data}
        self.assertEqual(traces[("1",)].marker.color, "#dc2626")
        self.assertEqual(traces[("2",)].marker.color, "#0072B2")
        self.assertEqual(traces[("geosphere:9",)].marker.color, "#9333EA")
        entry = self.app.callback_map["catchment-area-station-map.figure"]
        self.assertEqual({item["id"] for item in entry["inputs"]}, {
            "stations-data", "river-selector", "catchment-area-water-selection-status",
            "catchment-area-weather-selection-status", "sync-poll", "sync-request", "historical-tabs",
        })
        self.assertEqual(entry["state"], [
            {"id": "catchment-area-station-map", "property": "relayoutData"},
        ])

    def test_checkboxes_save_shared_hourly_choices_without_touching_daily_or_data(self):
        save_water = callback(self.app, "catchment-area-water-selection-status.children")
        save_weather = callback(self.app, "catchment-area-weather-selection-status.children")
        self.db.apply_selection(["2"], "gail", kind="water")
        weather_rows = callback(self.app, "catchment-area-weather-stations-table.data")([], "gail")[0]
        self.assertEqual(save_weather(["gail:geosphere:9"], "gail", weather_rows), "")
        self.assertEqual(save_water(["gail:2"], "gail", self.rows()), "")
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["2", "geosphere:9"])
        self.assertEqual(self.db.enabled_ids("gail"), ["2"])
        hourly = callback(self.app, "hourly-water-stations-table.data")([], "gail")
        self.assertEqual(hourly[1], ["gail:2"])
        self.assertEqual(hourly[4], ["gail:geosphere:9"])
        self.assertEqual(save_water(["isel:3"], "isel", self.rows("isel")), "")
        self.assertEqual(self.db.hourly_enabled_ids("isel"), ["3"])
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["2", "geosphere:9"])
        self.assertEqual(save_water([], "gail", self.rows()), "")
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["geosphere:9"])
        self.assertEqual(self.db.query("SELECT count(*) n FROM hourly_observations")[0]["n"], 2)
        # A change made by Hourly is read when Catchment Area is entered again.
        self.db.apply_hourly_selection(["1"], "gail", kind="water")
        self.assertEqual(callback(self.app, "catchment-area-water-stations-table.data")(
            [], "gail", None, None, "catchment-area")[1:], (["gail:1"], [0]))

    def test_selection_rejects_stale_or_invalid_edits_and_skips_unchanged_values(self):
        save = callback(self.app, "catchment-area-water-selection-status.children")
        rows = self.rows()
        with patch.object(self.db, "apply_hourly_selection") as apply:
            for selected, river, data in (
                (["gail:1"], "gail", rows),
                (["gail:1"], "isel", rows),
                ([], "isel", rows),
                (["isel:1"], "gail", rows),
                (["gail:geosphere:9"], "gail", rows),
                (["gail:missing"], "gail", rows),
                ([], "gail", rows[:1]),
                ([], "gail", None),
            ):
                self.assertIs(save(selected, river, data), no_update)
            apply.assert_not_called()
        with patch.object(self.db, "apply_hourly_selection", side_effect=ValueError("rejected")):
            self.assertEqual(save(["gail:2"], "gail", rows), "Could not save selection: rejected.")
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["1"])
        figure = callback(self.app, "catchment-area-station-map.figure")([], "gail")
        selected = next(trace for trace in figure.data if trace.name == "Water · selected")
        self.assertEqual(tuple(selected.customdata), ("1",))


if __name__ == "__main__":
    unittest.main()

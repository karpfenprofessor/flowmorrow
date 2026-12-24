"""Hourly station catalogue, independent selections and map contracts."""

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dash import html, no_update

from flowmorrow.app import create_app
from flowmorrow.app.hourly import layout as hourly_layout
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_app import find
from test_history import FakeClient, series, station


def weather_station(sid=9, **overrides):
    return dict({
        "id": f"geosphere:{sid}", "name": f"Weather {sid}", "kind": "weather",
        "provider": "geosphere", "watercourse": "", "lon": 13.1, "lat": 46.7,
        "closed": False,
        "metadata": {"type": "INDIVIDUAL", "group_id": None, "altitude": 1200},
    }, **overrides)


def callback(app, output):
    return next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                if output in key)


class HourlyStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = self.open()

    def open(self):
        db = Database(self.temp.name)
        self.addCleanup(db.close)
        return db

    def test_hourly_choices_are_independent_by_river_and_from_daily(self):
        self.db.save_stations([station("1"), station("2")], "gail")
        self.db.save_stations([station("1"), station("3")], "isel")
        self.db.apply_selection(["1"], "isel")
        self.db.apply_hourly_selection(["2"], "gail", kind="water")
        self.assertEqual(self.db.enabled_ids("gail"), [])
        self.assertEqual(self.db.enabled_ids("isel"), ["1"])
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["2"])
        self.assertEqual(self.db.hourly_enabled_ids("isel"), [])
        self.db.close()
        self.db = self.open()
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["2"])
        self.assertEqual(self.db.enabled_ids("gail"), [])
        rows = {s["id"]: s for s in self.db.hourly_stations("gail")}
        self.assertEqual(set(rows), {"1", "2"})
        self.assertTrue(rows["2"]["sync_enabled"])
        self.assertFalse(rows["1"]["sync_enabled"])

    def test_hourly_selection_validates_kind_stations_and_weather_history(self):
        self.db.save_stations([
            station("1"),
            weather_station(10, metadata={"type": "COMBINED", "group_id": None, "altitude": 900}),
            weather_station(11, metadata={"type": "INDIVIDUAL", "group_id": 10, "altitude": 950}),
            weather_station(12, metadata={"type": "INDIVIDUAL", "group_id": 10, "altitude": 1000}),
        ], "gail")
        with self.assertRaises(ValueError):
            self.db.apply_hourly_selection(["missing"], "gail")
        with self.assertRaises(ValueError):
            self.db.apply_hourly_selection(["geosphere:10"], "gail", kind="water")
        with self.assertRaises(ValueError):
            self.db.apply_hourly_selection(["geosphere:10", "geosphere:11"], "gail",
                                           kind="weather")
        self.assertEqual(self.db.hourly_enabled_ids("gail"), [])
        self.db.apply_hourly_selection(["geosphere:11"], "gail", kind="weather")
        self.db.apply_hourly_selection(["geosphere:11", "geosphere:12"], "gail",
                                       kind="weather")
        self.assertEqual(self.db.hourly_enabled_ids("gail"),
                         ["geosphere:11", "geosphere:12"])
        with self.assertRaises(ValueError):
            self.db.apply_hourly_selection(["1"], "unknown")

    def test_discovery_reload_and_unavailable_purges_remove_hourly_selections(self):
        self.db.save_stations([station("1"), station("2")], "gail")
        self.db.apply_hourly_selection(["1", "2"], "gail")
        self.db.save_stations([station("1")], "gail")
        self.assertEqual(self.db.hourly_enabled_ids("gail"), ["1"])
        self.db.apply_hourly_selection(["1"], "gail")
        self.db.reset_catchment("gail")
        self.assertEqual(self.db.hourly_enabled_ids("gail"), [])
        self.db.save_stations([weather_station(9)], "isel")
        self.db.apply_hourly_selection(["geosphere:9"], "isel")
        self.db.execute("UPDATE stations SET catalog_available=false WHERE id='geosphere:9'")
        with self.db.transaction() as con:
            self.db._purge_unavailable_stations(con)
        self.assertEqual(self.db.hourly_enabled_ids("isel"), [])


class HourlyAppTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), station("2"), weather_station(9)], "gail")
        self.db.save_stations([station("1"), station("3")], "isel")
        self.db.apply_selection(["2"], "gail")
        self.db.apply_hourly_selection(["1"], "gail", kind="water")
        self.db.apply_hourly_selection(["geosphere:9"], "gail", kind="weather")
        self.db.apply_hourly_selection(["3"], "isel", kind="water")
        self.db.save_series("1", [series("1")])
        self.db.execute("""
            INSERT INTO observations (series_id, day, value)
            VALUES ('1:Q-Tagesmittel', DATE '2023-01-01', 1.5)
        """)
        self.app = create_app(self.db, SyncManager(self.db, lambda: FakeClient()))

    def update_tables(self, river="gail"):
        return callback(self.app, "hourly-water-stations-table.data")([], river)

    def save_water(self, selected, table_rows, river="gail"):
        return callback(self.app, "hourly-selection-status.children")(
            selected, river, table_rows)

    def test_action_panels_use_daily_buttons_and_matching_collapsible_logs(self):
        layout = hourly_layout()
        self.assertIn("hourly-grid", layout.className.split())
        panels = [child for child in layout.children if isinstance(child, html.Section)]
        import_panel, weather_panel, stations_panel, map_panel = panels
        for panel, button_id, label, log_id, summary in (
            (import_panel, "hourly-import-button", "Import Station Data",
             "hourly-import-log", "Import log"),
            (weather_panel, "hourly-weather-download", "Check for new Station Data",
             "hourly-weather-log", "Sync log"),
        ):
            self.assertNotIn("station-panel", panel.className.split())
            button = find(panel, button_id)
            self.assertEqual(button.children, label)
            self.assertEqual(getattr(button, "className", None),
                             getattr(find(self.app.layout, "sync-button"), "className", None))
            details = next(child for child in panel.children if isinstance(child, html.Details))
            self.assertEqual(details.className, "log-panel")
            self.assertFalse(getattr(details, "open", False))
            self.assertEqual(details.children[0].children, summary)
            log = find(details, log_id)
            self.assertEqual(log.className, "log-output")
            self.assertEqual(log.role, "log")
            self.assertEqual(log.to_plotly_json()["props"]["aria-live"], "polite")
        self.assertIn("station-panel", stations_panel.className.split())
        self.assertIn("station-panel", map_panel.className.split())
        self.assertFalse(any(isinstance(child, html.H2) for child in weather_panel.children))
        self.assertIsNone(find(weather_panel, "hourly-weather-dates"))

    def test_weather_sync_calculates_dates_in_worker_not_page_state(self):
        entry = next(value for value in self.app.callback_map.values()
                     if any(item["id"] == "hourly-weather-download" for item in value["inputs"]))
        self.assertEqual(entry["state"], [
            {"id": "river-selector", "property": "value"},
        ])
        with patch.object(self.app.flowmorrow_hourly_weather, "start", return_value=True) as start:
            result = entry["callback"].__wrapped__(1, "gail")
        start.assert_called_once_with("gail")
        self.assertEqual(result, ("", False, False))
        import_entry = next(value for value in self.app._callback_list
                            if any(item["id"] == "hourly-import-button"
                                   for item in value["inputs"]))
        self.assertEqual(import_entry["running"]["runningOff"]["hourly-import-button.children"],
                         "Import Station Data")

    def test_tables_copy_daily_styles_without_showing_daily_measurements(self):
        water_daily = find(self.app.layout, "sync-stations-table")
        weather_daily = find(self.app.layout, "weather-stations-table")
        water_hourly = find(self.app.layout, "hourly-water-stations-table")
        weather_hourly = find(self.app.layout, "hourly-weather-stations-table")
        for hourly, daily in ((water_hourly, water_daily),
                              (weather_hourly, weather_daily)):
            self.assertEqual(hourly.columns, daily.columns)
            self.assertEqual(hourly.style_cell, daily.style_cell)
            self.assertEqual(hourly.style_header, daily.style_header)
            self.assertEqual(hourly.style_table, daily.style_table)
            self.assertEqual(hourly.style_cell_conditional, daily.style_cell_conditional)
            self.assertEqual(hourly.row_selectable, "multi")
        water_rows, water_selected, water_indices, weather_rows, weather_selected, weather_indices = (
            self.update_tables("gail"))
        self.assertEqual([row["name"] for row in water_rows], ["Station 1", "Station 2"])
        self.assertEqual(water_selected, ["gail:1"])
        self.assertEqual(water_indices, [0])
        self.assertEqual([row["name"] for row in weather_rows], ["Weather 9"])
        self.assertEqual(weather_selected, ["gail:geosphere:9"])
        self.assertEqual(weather_indices, [0])
        for row in water_rows + weather_rows:
            self.assertEqual(row["measurements"], "No imported hourly data")
            self.assertEqual(row["downloaded_measurements"], "None imported")
            self.assertEqual(row["measurement_completeness"], "None imported")
            self.assertEqual(row["last_success"], "—")
            self.assertTrue(row["official_status"])
            self.assertTrue(row["catalogue"])
        # Daily keeps its own selection and measurement information.
        self.assertEqual(self.db.enabled_ids("gail"), ["2"])
        daily_rows = callback(self.app, "sync-stations-table.data")(self.db.stations("gail"))
        self.assertNotEqual(daily_rows[0][0]["measurements"], "")

    def test_table_selection_saves_only_hourly_choices_and_switches_rivers(self):
        water_rows, _water_selected, _indices, _weather_rows, _, _ = self.update_tables("gail")
        self.assertEqual(self.save_water(["gail:1", "gail:2"], water_rows), "")
        self.assertEqual(self.db.hourly_enabled_ids("gail"),
                         ["1", "2", "geosphere:9"])
        self.assertEqual(self.db.enabled_ids("gail"), ["2"])
        self.assertIs(self.save_water(["gail:3"], water_rows), no_update)
        self.assertEqual(self.db.hourly_enabled_ids("gail"),
                         ["1", "2", "geosphere:9"])
        isel_rows, isel_selected, isel_indices, _, weather_selected, weather_indices = (
            self.update_tables("isel"))
        self.assertEqual([row["name"] for row in isel_rows], ["Station 1", "Station 3"])
        self.assertEqual(isel_selected, ["isel:3"])
        self.assertEqual(isel_indices, [1])
        self.assertEqual(weather_selected, [])
        self.assertEqual(weather_indices, [])

    def test_map_shows_only_hourly_selection_and_tooltips_omit_measurements(self):
        self.db.execute("UPDATE stations SET status='synced'")
        map_callback = self.app.callback_map["hourly-station-map.figure"]
        self.assertEqual({value["id"] for value in map_callback["inputs"]}, {
            "stations-data", "river-selector", "hourly-selection-status",
            "hourly-weather-selection-status",
            "sync-poll", "sync-request",
        })
        figure = callback(self.app, "hourly-station-map.figure")([], "gail")
        traces = {tuple(trace.customdata): trace for trace in figure.data}
        self.assertEqual(traces[("1",)]["marker"]["color"], "#0072B2")
        self.assertEqual(traces[("1",)]["marker"]["size"], 14)
        self.assertEqual(traces[("geosphere:9",)]["marker"]["color"], "#9333EA")
        self.assertEqual(traces[("geosphere:9",)]["marker"]["size"], 14)
        self.assertEqual(traces[("2",)]["marker"]["color"], "#9ca3af")
        self.assertEqual(traces[("2",)]["marker"]["size"], 10)
        for trace in figure.data:
            for text in trace.text:
                self.assertEqual([line.split(": ", 1)[0] for line in text.split("<br>")],
                                 ["Name", "ID", "Status"])
                self.assertNotIn("Discharge", text)
                self.assertNotIn("Available measurements", text)
                self.assertNotIn("synced", text)
                self.assertIn("Status: Active", text)
        figure = callback(self.app, "hourly-station-map.figure")([], "isel")
        self.assertEqual(figure.layout.uirevision, "isel-map")
        self.assertEqual({tuple(t.customdata) for t in figure.data}, {("1",), ("3",)})


if __name__ == "__main__":
    unittest.main()

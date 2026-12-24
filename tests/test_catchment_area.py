"""Offline contracts for the read-only Catchment Area water station catalogue."""

from tempfile import TemporaryDirectory
import unittest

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
        self.assertEqual([key for key in self.app.callback_map
                          if "catchment-area" in key],
                         ["catchment-area-water-stations-table.data"])


if __name__ == "__main__":
    unittest.main()

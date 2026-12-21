"""Offline tests for the station table's stored measurement date ranges."""

from tempfile import TemporaryDirectory
import unittest

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from test_app import find
from test_history import series, station


class StationCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([station(), station("2")])
        self.daily = series()
        self.monthly = dict(self.daily, id="1:Q-monthly", frequency="monthly")
        self.temperature = dict(self.daily, id="1:WT-monthly",
                                parameter="water_temperature", frequency="monthly", unit="°C")
        self.db.save_series("1", [self.daily, self.monthly, self.temperature])

    def add_values(self, descriptor, values):
        for day, value in values:
            self.db.execute("INSERT INTO observations (series_id, day, value, last_sync) VALUES (?, ?, ?, 'test-run')",
                            [descriptor["id"], day, value])

    def callback(self, app, output):
        return next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                    if output in key)

    def test_ranges_are_per_series_and_ignore_missing_boundary_values(self):
        self.add_values(self.daily, [
            ("1980-01-01", None), ("1981-01-01", 0), ("2026-12-19", 2),
            ("2026-12-20", None),
        ])
        self.add_values(self.monthly, [("1990-03-01", 3), ("2020-05-01", 4)])
        self.add_values(self.temperature, [("2000-01-01", None)])
        stations = self.db.stations()
        coverage = {item["id"]: item for item in stations[0]["downloaded_measurements"]}
        self.assertEqual((coverage[self.daily["id"]]["first_day"],
                          coverage[self.daily["id"]]["last_day"]),
                         ("1981-01-01", "2026-12-19"))
        self.assertEqual((coverage[self.monthly["id"]]["first_day"],
                          coverage[self.monthly["id"]]["last_day"]),
                         ("1990-03-01", "2020-05-01"))
        self.assertIsNone(coverage[self.temperature["id"]]["first_day"])
        self.assertIsNone(coverage[self.temperature["id"]]["last_day"])
        self.assertEqual(stations[1]["downloaded_measurements"], [])

    def test_retained_series_and_shared_stations_show_stored_dates(self):
        self.add_values(self.daily, [("1981-01-01", 1), ("2026-12-19", 2)])
        self.db.save_series("1", [])
        self.db.save_stations([station()], "isel")
        gail = self.db.stations()[0]["downloaded_measurements"]
        isel = self.db.stations("isel")[0]["downloaded_measurements"]
        self.assertEqual(gail, isel)
        self.assertEqual(gail[0]["first_day"], "1981-01-01")
        self.assertEqual(gail[0]["last_day"], "2026-12-19")
        self.assertEqual({item["station_id"] for item in isel}, {"1"})

    def test_daily_completeness_counts_nulls_and_absent_dates_including_leap_day(self):
        self.add_values(self.daily, [
            ("2024-02-26", None), ("2024-02-27", 0), ("2024-02-28", None),
            ("2024-03-01", 2), ("2024-03-02", None),
        ])
        coverage = self.db.stations()[0]["downloaded_measurements"][0]
        self.assertEqual(coverage["expected_values"], 4)
        self.assertEqual(coverage["valid_values"], 2)
        self.assertEqual(coverage["missing_values"], 2)
        self.assertEqual(coverage["missing_percentage"], 50)

    def test_monthly_completeness_counts_calendar_months_across_years(self):
        self.add_values(self.monthly, [
            ("2023-10-01", None), ("2023-11-01", 1), ("2023-12-01", None),
            ("2024-02-01", 2), ("2024-03-01", None),
        ])
        coverage = self.db.stations()[0]["downloaded_measurements"][1]
        self.assertEqual(coverage["expected_values"], 4)
        self.assertEqual(coverage["valid_values"], 2)
        self.assertEqual(coverage["missing_values"], 2)
        self.assertEqual(coverage["missing_percentage"], 50)

    def test_completeness_formats_percentages_and_undownloaded_series(self):
        self.add_values(self.daily, [("2024-01-01", 1), ("2024-01-03", 2)])
        self.add_values(self.monthly, [("2024-01-01", 3)])
        self.add_values(self.temperature, [("2024-01-01", None)])
        app = create_app(self.db)
        table = find(app.layout, "sync-stations-table")
        columns = [column["id"] for column in table.columns]
        self.assertEqual(columns[columns.index("downloaded_measurements") + 1],
                         "measurement_completeness")
        self.assertIn("absent dates", table.tooltip_header["measurement_completeness"])
        rows, _, _ = self.callback(app, "sync-stations-table.data")(self.db.stations())
        self.assertEqual(rows[0]["measurement_completeness"].splitlines(), [
            "Discharge (daily, m³/s): 3 expected · 1 missing (33.3%)",
            "Discharge (monthly, m³/s): 1 expected · 0 missing (0.0%)",
            "Water temperature (monthly, °C): Not downloaded",
        ])
        self.assertEqual(rows[1]["measurement_completeness"], "None downloaded")
        empty = self.db.stations()[0]["downloaded_measurements"][2]
        self.assertIsNone(empty["expected_values"])
        self.assertEqual(empty["valid_values"], 0)
        self.assertIsNone(empty["missing_values"])
        self.assertIsNone(empty["missing_percentage"])

    def test_poll_refreshes_completeness_when_gap_is_filled_without_range_change(self):
        self.add_values(self.daily, [("2024-01-01", 1), ("2024-01-03", 2)])
        app = create_app(self.db)
        refresh = self.callback(app, "sync-details.children")
        initial = refresh(0, None, "gail", [], None, None, 0)
        self.add_values(self.daily, [("2024-01-02", 3)])
        updated = refresh(1, None, "gail", initial[0], initial[3], None, 0)
        self.assertIsNot(updated[0], no_update)
        self.assertIs(updated[3], no_update)
        rows, _, _ = self.callback(app, "sync-stations-table.data")(updated[0])
        self.assertIn("3 expected · 0 missing (0.0%)", rows[0]["measurement_completeness"])

    def test_table_formats_each_series_on_its_own_line(self):
        self.add_values(self.daily, [("1981-01-01", 1), ("2026-12-19", 2)])
        self.add_values(self.monthly, [("1990-03-01", 3)])
        app = create_app(self.db)
        table = find(app.layout, "sync-stations-table")
        columns = [column["id"] for column in table.columns]
        self.assertEqual(columns[columns.index("measurements") + 1], "downloaded_measurements")
        self.assertIn("gaps may exist", table.tooltip_header["downloaded_measurements"])
        self.assertTrue(any(style.get("whiteSpace") == "pre-line"
                            for style in table.style_cell_conditional))
        rows, selected, indices = self.callback(app, "sync-stations-table.data")(self.db.stations())
        self.assertEqual(rows[0]["downloaded_measurements"].splitlines(), [
            "Discharge (daily, m³/s): 1981-01-01 → 2026-12-19",
            "Discharge (monthly, m³/s): 1990-03-01 → 1990-03-01",
            "Water temperature (monthly, °C): Not downloaded",
        ])
        self.assertEqual(rows[1]["downloaded_measurements"], "None downloaded")
        self.assertEqual(selected, [])
        self.assertEqual(indices, [])

    def test_poll_refreshes_coverage_even_when_latest_discharge_date_is_unchanged(self):
        self.add_values(self.daily, [("2026-12-19", 2)])
        app = create_app(self.db)
        refresh = self.callback(app, "sync-details.children")
        initial = refresh(0, None, "gail", [], None, None, 0)
        # A newly stored temperature date must update the station table even
        # though the chart's latest discharge date has not changed.
        self.add_values(self.temperature, [("2020-05-01", 4)])
        updated = refresh(1, None, "gail", initial[0], initial[3], None, 0)
        self.assertIsNot(updated[0], no_update)
        self.assertIs(updated[3], no_update)
        rows, _, _ = self.callback(app, "sync-stations-table.data")(updated[0])
        self.assertIn("Water temperature (monthly, °C): 2020-05-01 → 2020-05-01",
                      rows[0]["downloaded_measurements"])
        unchanged = refresh(2, None, "gail", updated[0], initial[3], None, 0)
        self.assertIs(unchanged[0], no_update)

"""Offline chart scope, inclusive dates, gaps and callback coverage."""

from datetime import datetime
from tempfile import TemporaryDirectory
import unittest

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.app.chart_viewer import figure
from flowmorrow.storage.chart_viewer import coverage, measurements, selected_gauges
from flowmorrow.storage.database import Database
from helpers import callback, station, weather_station


class ChartViewerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Database(temporary.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), station("2"), station("9"), weather_station()])
        self.db.save_stations([station("1"), station("3")], "isel")
        self.db.apply_selection(["1", "9", "geosphere:1"])
        self.db.apply_selection(["3"], "isel")
        for gauge, sid in ((10, "1"), (20, "2"), (30, "3")):
            self.db.execute("INSERT INTO lamah_gauges VALUES (?, ?)", [gauge, sid])
            for stamp, value in (("2000-01-01 00:00", 1.5), ("2000-01-01 01:00", None),
                                 ("2000-01-01 03:00", 3.5), ("2000-01-02 23:00", 4.5),
                                 ("2000-01-03 00:00", 5.5)):
                self.db.execute("INSERT INTO lamah_discharge_hourly "
                                "(gauge_id, observed_at, qobs) VALUES (?, ?, ?)",
                                [gauge, stamp, value])
                self.db.execute("INSERT INTO lamah_b_weather_hourly "
                                "(gauge_id, observed_at, prec) VALUES (?, ?, ?)",
                                [gauge, stamp, value])
        self.app = create_app(self.db)
        self.dates = callback(self.app, "chart-viewer-context.data")
        self.display = callback(self.app, "chart-viewer-chart.figure")

    def test_scope_and_inclusive_dates_leave_source_unchanged(self):
        gauges = selected_gauges(self.db, "gail")
        self.assertEqual([g["gauge_id"] for g in gauges], [10])
        self.assertEqual([g["gauge_id"] for g in selected_gauges(self.db, "isel")], [30])
        self.assertEqual(coverage(self.db, gauges), ("2000-01-01", "2000-01-03"))
        before = self.db.query("SELECT * FROM lamah_discharge_hourly ORDER BY ALL")
        q, p = measurements(self.db, gauges, "2000-01-01", "2000-01-02")
        self.assertEqual([r["value"] for r in q], [1.5, None, 3.5, 4.5])
        self.assertEqual(q, p)
        self.assertEqual(q[-1]["observed_at"], datetime(2000, 1, 2, 23))
        self.assertEqual(before, self.db.query("SELECT * FROM lamah_discharge_hourly ORDER BY ALL"))
        with self.assertRaises(ValueError):
            measurements(self.db, gauges, "2000-01-03", "2000-01-01")

    def test_linked_panels_matching_colors_and_explicit_gaps(self):
        gauges = selected_gauges(self.db, "gail")
        q, p = measurements(self.db, gauges, "2000-01-01", "2000-01-01")
        fig = figure(gauges, q, p)
        self.assertEqual(len(fig.data), 2)
        discharge, precipitation = fig.data
        self.assertEqual(discharge.line.color, precipitation.line.color)
        self.assertEqual(discharge.legendgroup, precipitation.legendgroup)
        self.assertTrue(discharge.showlegend)
        self.assertFalse(precipitation.showlegend)
        self.assertFalse(discharge.connectgaps)
        self.assertEqual(list(discharge.y), [1.5, None, None, 3.5])
        self.assertEqual(discharge.x[2], datetime(2000, 1, 1, 2))
        self.assertEqual(fig.layout.xaxis.matches, "x2")
        self.assertEqual(fig.layout.legend.groupclick, "togglegroup")

    def test_date_defaults_preservation_river_switch_and_lazy_queries(self):
        self.assertEqual(self.dates("gail", "model", "chart-viewer", None, "", [],
                                    None, None, None), (no_update,) * 5)
        result = self.dates("gail", "historical", "chart-viewer", None, "", [],
                            None, None, None)
        self.assertEqual(result[:4], ("2000-01-01", "2000-01-03", "2000-01-01", "2000-01-03"))
        context = result[-1]
        result = self.dates("gail", "historical", "chart-viewer", None, "", [],
                            "2000-01-02", "2000-01-02", context)
        self.assertEqual(result[2:4], ("2000-01-02", "2000-01-02"))
        result = self.dates("isel", "historical", "chart-viewer", None, "", [],
                            "2000-01-02", "2000-01-02", context)
        self.assertEqual(result[2:4], ("2000-01-01", "2000-01-03"))
        self.assertEqual(result[-1]["gauges"][0]["gauge_id"], 30)

    def test_empty_missing_invalid_and_stale_river_states(self):
        context = {"river": "gail", "gauges": []}
        fig, status = self.display(context, "2000-01-01", "2000-01-01", "gail")
        self.assertEqual(len(fig.data), 2)  # Server selection, not browser IDs.
        self.assertNotIn("No readings", status)
        fig, status = self.display(context, "2001-01-01", "2001-01-01", "gail")
        self.assertIn("No readings", status)
        self.assertEqual(len(fig.data[0].x), 0)
        _, status = self.display(context, "2000-01-03", "2000-01-01", "gail")
        self.assertIn("Start date", status)
        self.assertEqual(len(self.display(context, "2000-01-01", "2000-01-01", "isel")[0].data), 0)
        self.db.apply_selection([])
        self.assertEqual(selected_gauges(self.db, "gail"), [])
        self.assertEqual(coverage(self.db, []), (None, None))
        _, status = self.display(context, None, None, "gail")
        self.assertIn("Check water stations", status)

    def test_unavailable_stations_are_excluded(self):
        self.db.execute("UPDATE stations SET catalog_available=false WHERE id='1'")
        self.assertEqual(selected_gauges(self.db, "gail"), [])

"""Offline regression tests for provider status labels on saved catalogues."""

import json
from tempfile import TemporaryDirectory
import unittest

from flowmorrow.app.stations import station_rows
from flowmorrow.app.views import station_map
from flowmorrow.formatting import station_status
from flowmorrow.storage.database import Database
from helpers import station, weather_station


class StationStatusTests(unittest.TestCase):
    def test_provider_flags_and_missing_weather_activity(self):
        closed = station()
        closed["metadata"]["aufgelassen"] = "2021"
        unknown = weather_station(3)
        del unknown["metadata"]["is_active"]
        cases = [
            (station(), "Active"),
            (closed, "Closed"),
            (dict(station(), closed=True), "Closed"),
            (weather_station(), "Active"),
            (weather_station(2, is_active=False), "Inactive"),
            (unknown, "Unknown"),
            (weather_station(4, is_active=None), "Unknown"),
        ]
        for item, expected in cases:
            for serialized in (False, True):
                with self.subTest(expected=expected, serialized=serialized, station=item):
                    record = {**item, "metadata": json.dumps(item["metadata"])} if serialized else item
                    self.assertEqual(station_status(record), expected)

    def test_saved_provider_flags_label_tables_and_map_without_rediscovery(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            self.addCleanup(db.close)
            closed = station()
            closed["metadata"]["aufgelassen"] = "2021"
            unknown = weather_station(3)
            del unknown["metadata"]["is_active"]
            db.save_stations([closed, weather_station(2, is_active=False), unknown])
            db.apply_selection(["1", "geosphere:2", "geosphere:3"])
            stations = db.catchment_stations()
            rows, selected, _ = station_rows(stations)
            self.assertEqual({row["station_id"]: row["official_status"] for row in rows},
                             {"1": "Closed", "2": "Inactive", "3": "Unknown"})
            self.assertTrue(all(row["catalogue"] == "Available" for row in rows))
            self.assertEqual(set(selected), {"gail:1", "gail:geosphere:2", "gail:geosphere:3"})
            figure = station_map(
                [{**item, "measurement_details": False} for item in stations],
                db.selected_station_ids(),
            )
            labels = {sid: text for trace in figure.data
                      for sid, text in zip(trace.customdata, trace.text)}
            for sid, status in (("1", "Closed"), ("geosphere:2", "Inactive"),
                                ("geosphere:3", "Unknown")):
                self.assertIn(f"Status: {status}", labels[sid])

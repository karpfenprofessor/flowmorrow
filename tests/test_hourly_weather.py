"""Offline hourly weather provider, persistence, worker and UI regressions."""

from copy import deepcopy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import unittest
from unittest.mock import patch

import httpx

from flowmorrow.app import create_app
from flowmorrow.hourly_weather import HourlyWeatherDownloader
from flowmorrow.providers.hourly_weather import (
    BASE, DATASET, HourlyWeatherClient, parse_chunk, utc_timestamp,
)
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_history import station
from test_hourly import callback, weather_station


START = utc_timestamp("2023-01-01T00:00:00Z")
END = utc_timestamp("2023-01-01T23:00:00Z")
PARAMETERS = {
    "rr": {"name": "rr", "unit": "mm"},
    "tl": {"name": "tl", "unit": "°C"},
}
METADATA = {
    "start_time": START.isoformat(), "end_time": END.isoformat(),
    "stations": [{"id": 9, "is_active": True, "valid_from": START.isoformat(),
                  "valid_to": END.isoformat()}],
    "parameters": [*PARAMETERS.values(), {"name": "rr_flag"}, {"name": "tl_flag"}],
}


def response():
    return {
        "type": "FeatureCollection",
        "timestamps": ["2023-01-01T00:00:00Z", "2023-01-01T02:00:00Z"],
        "features": [{"properties": {
            "station": 9, "parameters": {
                "rr": {"unit": "mm", "data": [-1, None]},
                "rr_flag": {"data": [20.0, None]},
                "tl": {"unit": "°C", "data": [-1, 2]},
                "tl_flag": {"data": [20, 0]},
            },
        }}],
    }


def chunk(data=None):
    data = response() if data is None else data
    return {
        "station_id": "geosphere:9", "start": START, "end": END,
        "url": BASE, "body": json.dumps(data).encode(),
        "values": parse_chunk(data, "geosphere:9", PARAMETERS, START, END),
        "metadata": {"dataset": DATASET, "parameters": PARAMETERS},
    }


class HourlyProviderTests(unittest.TestCase):
    def test_source_values_flags_gaps_and_temperature_are_preserved(self):
        values = chunk()["values"]
        self.assertEqual(values["rr"].iloc[0]["value"], 0)
        self.assertEqual(values["rr"].iloc[0]["original_value"], "-1")
        self.assertEqual(values["rr"].iloc[0]["quality_flag"], "20")
        self.assertEqual(values["tl"].iloc[0]["value"], -1)
        self.assertEqual(len(values["rr"]), 2)  # Do not fill the missing hour.
        self.assertTrue(math.isnan(values["rr"].iloc[1]["value"]))
        self.assertIsNone(values["rr"].iloc[0]["observed_at"].tzinfo)
        self.assertEqual(utc_timestamp("2023-01-01T01:00+01:00"), START)

    def test_invalid_responses_reject_the_whole_chunk(self):
        mutations = [
            lambda d: d["features"][0]["properties"].update(station=10),
            lambda d: d["timestamps"].__setitem__(1, d["timestamps"][0]),
            lambda d: d["timestamps"].__setitem__(0, "2023-01-01T00:30Z"),
            lambda d: d["timestamps"].__setitem__(0, "not-a-timestamp"),
            lambda d: d["timestamps"].__setitem__(1, "2023-01-02T00:00Z"),
            lambda d: d["features"][0]["properties"]["parameters"]["tl"].update(unit="K"),
            lambda d: d["features"][0]["properties"]["parameters"]["tl"].update(data=[1]),
            lambda d: d["features"][0]["properties"]["parameters"]["tl"].update(data=[True, 1]),
            lambda d: d["features"][0]["properties"]["parameters"]["tl"].update(data=[float("inf"), 1]),
            lambda d: d["features"][0]["properties"]["parameters"]["tl_flag"].update(data=[1.5, 1]),
        ]
        for mutate in mutations:
            data = response()
            mutate(data)
            with self.subTest(mutation=mutate), self.assertRaises((ValueError, KeyError)):
                chunk(data)

    def test_unqualified_observations_and_explicit_offsets_use_utc(self):
        for stamps in (
            ["2023-01-01T00:00:00", "2023-01-01T02:00:00"],
            ["2023-01-01T01:00:00+01:00", "2023-01-01T03:00:00+01:00"],
            ["2022-12-31T19:00:00-05:00", "2022-12-31T21:00:00-05:00"],
        ):
            with self.subTest(timestamps=stamps):
                data = response()
                data["timestamps"] = stamps
                parsed = chunk(data)["values"]
                expected = chunk()["values"]
                for code in PARAMETERS:
                    self.assertTrue(parsed[code].equals(expected[code]))
        self.assertEqual(utc_timestamp("2023-01-01T00:00:00"), START)

    def test_unqualified_metadata_and_observations_download_as_utc(self):
        client = HourlyWeatherClient()
        self.addCleanup(client.close)
        metadata = deepcopy(METADATA)
        for key in ("start_time", "end_time"):
            metadata[key] = metadata[key].removesuffix("+00:00")
        for key in ("valid_from", "valid_to"):
            metadata["stations"][0][key] = metadata["stations"][0][key].removesuffix("+00:00")
        data = response()
        data["timestamps"] = [stamp.removesuffix("Z") for stamp in data["timestamps"]]

        def get(url, **kwargs):
            if url.endswith("/metadata"):
                return httpx.Response(200, json=metadata)
            self.assertEqual(kwargs["params"]["start"], START.isoformat())
            self.assertEqual(kwargs["params"]["end"], END.isoformat())
            return httpx.Response(200, json=data,
                                  request=httpx.Request("GET", url, params=kwargs["params"]))

        with patch.object(client, "get", side_effect=get):
            chunks = list(client.chunks("geosphere:9",
                                       utc_timestamp("2022-01-01T00:00Z"),
                                       utc_timestamp("2024-01-01T00:00Z")))
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["start"], START)
        self.assertEqual(chunks[0]["end"], END)
        self.assertEqual(chunks[0]["values"]["tl"].iloc[0]["observed_at"],
                         START.replace(tzinfo=None))

    def test_chunk_budget_boundaries_and_metadata_clipping(self):
        client = HourlyWeatherClient()
        self.addCleanup(client.close)
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs))
            if url.endswith("/metadata"):
                return httpx.Response(200, json=deepcopy(METADATA))
            params = kwargs["params"]
            data = response()
            data["timestamps"] = [params["start"]]
            for value in data["features"][0]["properties"]["parameters"].values():
                value["data"] = value["data"][:1]
            return httpx.Response(200, json=data, request=httpx.Request("GET", url, params=params))

        with patch.object(client, "get", side_effect=get), patch(
            "flowmorrow.providers.hourly_weather.POINT_BUDGET", 8
        ):
            chunks = list(client.chunks("geosphere:9",
                                       utc_timestamp("2022-01-01T00:00Z"),
                                       utc_timestamp("2024-01-01T00:00Z")))
        self.assertEqual(len(chunks), 12)
        self.assertEqual(chunks[0]["start"], START)
        self.assertEqual(chunks[-1]["end"], END)
        self.assertEqual(chunks[1]["start"].hour, 2)
        self.assertEqual(calls[1][1]["params"]["parameters"], "rr,rr_flag,tl,tl_flag")
        with self.assertRaisesRegex(ValueError, "No hourly coverage"):
            list(client.chunks("geosphere:9", utc_timestamp("2024-01-01T00:00Z"),
                               utc_timestamp("2024-01-02T00:00Z")))
        with self.assertRaisesRegex(ValueError, "active hourly"):
            list(client.chunks("geosphere:99", START, END))

    def test_rate_limit_uses_existing_retry_handling(self):
        client = HourlyWeatherClient()
        self.addCleanup(client.close)
        request = httpx.Request("GET", BASE)
        response_429 = httpx.Response(429, request=request,
                                     headers={"x-ratelimit-remaining-hour": "0"})
        with patch("flowmorrow.providers.ehyd.EhydClient.get",
                   side_effect=httpx.HTTPStatusError("quota", request=request,
                                                    response=response_429)):
            with self.assertRaisesRegex(RuntimeError, "request limit"):
                client.get(BASE)


class HourlyWeatherStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), weather_station()], "gail")
        self.db.save_stations([weather_station()], "isel")
        self.db.apply_hourly_selection(["geosphere:9"], "gail", kind="weather")
        self.guard = Lock()
        self.worker = HourlyWeatherDownloader(self.db, self.guard)

    def test_publication_corrections_omissions_archives_scope_and_restart(self):
        self.worker._publish(chunk())
        series = self.db.query("SELECT * FROM hourly_series ORDER BY parameter")
        self.assertEqual(len(series), 2)
        self.assertTrue(all(s["time_basis"] == "UTC" for s in series))
        readings = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        self.assertEqual(len(readings), 4)
        archives = self.db.query("SELECT * FROM hourly_weather_chunks")
        self.assertTrue(Path(archives[0]["archive_path"]).is_file())
        self.assertEqual(Path(archives[0]["archive_path"]).read_bytes(), chunk()["body"])
        changed = response()
        changed["timestamps"] = changed["timestamps"][:1]
        for value in changed["features"][0]["properties"]["parameters"].values():
            value["data"] = value["data"][:1]
        changed["features"][0]["properties"]["parameters"]["rr"]["data"] = [3]
        self.worker._publish(chunk(changed))
        self.worker._publish(chunk(changed))
        readings = self.db.query("SELECT * FROM hourly_observations")
        self.assertEqual(len(readings), 4)
        self.assertEqual(self.db.query(
            "SELECT value FROM hourly_observations WHERE series_id LIKE '%:rr' "
            "ORDER BY observed_at"), [{"value": 3}, {"value": None}])
        self.assertFalse(Path(archives[0]["archive_path"]).exists())
        self.assertEqual(self.db.query("SELECT * FROM observations"), [])
        self.assertEqual(self.db.enabled_ids(), [])
        self.db.apply_hourly_selection([], "gail", kind="weather")
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 4)
        self.assertEqual(self.db.hourly_enabled_ids("isel"), [])
        self.assertEqual(len(self.db.hourly_stations("isel")[0]["downloaded_measurements"]), 2)
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 4)

    def test_database_failure_keeps_previous_chunk_and_archive(self):
        self.worker._publish(chunk())
        old_series = self.db.query("SELECT * FROM hourly_series ORDER BY id")
        old_values = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        old_chunks = self.db.query("SELECT * FROM hourly_weather_chunks")
        self.db.execute("CREATE UNIQUE INDEX weather_unique ON hourly_observations(value)")
        data = response()
        data["features"][0]["properties"]["parameters"]["rr"]["data"] = [8, 8]
        with self.assertRaises(Exception):
            self.worker._publish(chunk(data))
        self.assertEqual(self.db.query("SELECT * FROM hourly_series ORDER BY id"), old_series)
        self.assertEqual(self.db.query(
            "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"), old_values)
        self.assertEqual(self.db.query("SELECT * FROM hourly_weather_chunks"), old_chunks)
        self.assertEqual(list((Path(self.temp.name) / "hourly/weather/raw").glob("*")),
                         [Path(old_chunks[0]["archive_path"])])

    def test_worker_guard_selection_partial_failure_and_ui(self):
        class FakeClient:
            def chunks(self, sid, start, end):
                assert sid == "geosphere:9"
                yield chunk()
                raise RuntimeError("quota exhausted")

            def close(self):
                pass

        self.worker.client_factory = FakeClient
        self.guard.acquire()
        self.assertFalse(self.worker.start("gail", "2023-01-01", "2023-01-01", False))
        self.guard.release()
        self.assertTrue(self.worker.start("gail", "2023-01-01", "2023-01-01", False))
        state = self.worker.state()
        self.assertFalse(state["busy"])
        self.assertFalse(self.guard.locked())
        self.assertIn("failed after 1 committed", state["log"])
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 4)
        self.worker.start("isel", "2023-01-01", "2023-01-01", False)
        self.assertIn("Select hourly weather", self.worker.state()["log"])
        for start, end in [("2023-01-02", "2023-01-01"), ("bad", "2023-01-01")]:
            with self.assertRaises(ValueError):
                self.worker.start("gail", start, end, False)

        manager = SyncManager(self.db)
        app = create_app(self.db, manager)
        self.assertIs(app.flowmorrow_hourly_weather.guard, manager.guard)
        app.flowmorrow_hourly_weather._state = state
        progress = callback(app, "hourly-weather-result.data")
        self.assertEqual(progress(1, "gail", None)[1], state["log"])
        self.assertTrue(progress(1, "gail", None)[3])  # Stop polling after completion.
        self.assertEqual(progress(1, "isel", None)[1], "")
        rows = callback(app, "hourly-water-stations-table.data")([], "gail", None, state)
        self.assertIn("precipitation (hourly)", rows[3][0]["measurements"])
        start = callback(app, "hourly-weather-start-status.children")
        self.assertIn("Choose both", start(1, "gail", None, None)[0])
        with patch.object(app.flowmorrow_hourly_weather, "start", return_value=True) as launch:
            self.assertEqual(start(1, "gail", "2023-01-01", "2023-01-01")[1:],
                             (False, False))
            launch.assert_called_once_with("gail", "2023-01-01", "2023-01-01")
        manager.guard.acquire()
        try:
            self.assertIn("Wait", start(1, "gail", "2023-01-01", "2023-01-01")[0])
        finally:
            manager.guard.release()

    def test_archive_staging_failure_never_commits_a_reference(self):
        self.worker._publish(chunk())
        old = self.db.query("SELECT * FROM hourly_weather_chunks")
        with patch("flowmorrow.hourly_weather.os.replace", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.worker._publish(chunk())
        self.assertEqual(self.db.query("SELECT * FROM hourly_weather_chunks"), old)
        self.assertTrue(Path(old[0]["archive_path"]).is_file())
        self.assertEqual(list((Path(self.temp.name) / "hourly/weather/raw").glob("*.tmp")), [])

    def test_additive_migration_preserves_existing_discharge(self):
        # Reconstruct the prior schema after creating representative discharge data.
        self.db.execute("""
            INSERT INTO hourly_series (id, station_id, parameter, unit, source_path)
            VALUES ('1:discharge:hourly', '1', 'discharge', 'm³/s', 'original.csv')
        """)
        self.db.execute("""
            INSERT INTO hourly_observations
                (series_id, observed_at, value, original_value, ckhs, qceq, qcol)
            VALUES ('1:discharge:hourly', TIMESTAMP '2023-01-01', 1, '1', '2', '3', '4')
        """)
        self.db.execute("ALTER TABLE hourly_series DROP COLUMN time_basis")
        self.db.execute("ALTER TABLE hourly_series DROP COLUMN metadata")
        self.db.execute("ALTER TABLE hourly_observations DROP COLUMN quality_flag")
        self.db.execute("DROP TABLE hourly_weather_chunks")
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.query("SELECT time_basis FROM hourly_series"),
                         [{"time_basis": "unspecified wall-clock"}])
        row = self.db.query("SELECT * FROM hourly_observations")[0]
        self.assertEqual((row["value"], row["ckhs"], row["qceq"], row["qcol"]),
                         (1, "2", "3", "4"))
        self.assertIsNone(row["quality_flag"])


if __name__ == "__main__":
    unittest.main()

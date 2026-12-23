"""Offline hourly weather provider, persistence, worker and UI regressions."""

from copy import deepcopy
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import unittest
from unittest.mock import patch

import httpx

from flowmorrow.app import create_app
from flowmorrow.hourly_weather import EARLIEST_HOUR, HourlyWeatherDownloader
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

    def test_empty_responses_are_valid_only_when_their_structure_is_valid(self):
        empty = response()
        empty["timestamps"] = []
        for product in empty["features"][0]["properties"]["parameters"].values():
            product["data"] = []
        values = parse_chunk(empty, "geosphere:9", PARAMETERS, START, END)
        self.assertEqual(set(values), {"rr", "tl"})
        self.assertTrue(all(frame.empty for frame in values.values()))
        self.assertEqual(parse_chunk(
            {"type": "FeatureCollection", "features": [], "timestamps": []},
            "geosphere:9", PARAMETERS, START, END), {})
        mutations = [
            lambda d: d.pop("timestamps"),
            lambda d: d.update(timestamps=None),
            lambda d: d.update(timestamps=""),
            lambda d: d.update(features=None),
            lambda d: d["features"][0]["properties"].update(station=10),
            lambda d: d["features"][0]["properties"]["parameters"]["rr"].update(unit="K"),
            lambda d: d["features"][0]["properties"]["parameters"]["rr"].update(data=[1]),
            lambda d: d["features"][0]["properties"]["parameters"]["rr"].update(data=None),
            lambda d: d["features"][0]["properties"]["parameters"].pop("tl_flag"),
        ]
        for mutate in mutations:
            data = deepcopy(empty)
            mutate(data)
            with self.subTest(mutation=mutate), self.assertRaises((ValueError, KeyError)):
                parse_chunk(data, "geosphere:9", PARAMETERS, START, END)
        with self.assertRaises(ValueError):
            parse_chunk({"type": "FeatureCollection", "features": [],
                         "timestamps": [START.isoformat()]},
                        "geosphere:9", PARAMETERS, START, END)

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

    def test_request_can_target_only_missing_parameter(self):
        client = HourlyWeatherClient()
        self.addCleanup(client.close)

        def get(url, **kwargs):
            if url.endswith("/metadata"):
                return httpx.Response(200, json=deepcopy(METADATA))
            self.assertEqual(kwargs["params"]["parameters"], "tl,tl_flag")
            return httpx.Response(200, json=response(),
                                  request=httpx.Request("GET", url, params=kwargs["params"]))

        with patch.object(client, "get", side_effect=get):
            downloaded = list(client.chunks("geosphere:9", START, END, codes=["tl"]))
        self.assertEqual(set(downloaded[0]["values"]), {"tl"})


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

    def test_database_only_publication_corrections_omissions_scope_and_restart(self):
        self.worker._publish(chunk())
        series = self.db.query("SELECT * FROM hourly_series ORDER BY parameter")
        self.assertEqual(len(series), 2)
        self.assertTrue(all(s["time_basis"] == "UTC" for s in series))
        readings = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        self.assertEqual(len(readings), 4)
        chunks = self.db.query("SELECT * FROM hourly_weather_chunks")
        self.assertNotIn("archive_path", chunks[0])
        self.assertEqual(chunks[0]["url"], BASE)
        self.assertEqual(len(chunks[0]["checksum"]), 64)
        self.assertFalse((Path(self.temp.name) / "hourly").exists())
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
        self.assertFalse((Path(self.temp.name) / "hourly").exists())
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

    def test_database_failure_keeps_previous_chunk_and_readings_without_files(self):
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
        self.assertFalse((Path(self.temp.name) / "hourly").exists())

    def test_worker_guard_partial_failure_empty_catchment_and_ui(self):
        class FakeClient:
            def coverage(self, sid, start, end):
                return START, END, PARAMETERS

            def chunks(self, sid, start, end, codes=None):
                assert sid == "geosphere:9"
                yield chunk()
                raise RuntimeError("quota exhausted")

            def close(self):
                pass

        self.worker.client_factory = FakeClient
        self.guard.acquire()
        self.assertFalse(self.worker.start("gail", background=False))
        self.guard.release()
        self.assertTrue(self.worker.start("gail", background=False))
        state = self.worker.state()
        self.assertFalse(state["busy"])
        self.assertFalse(self.guard.locked())
        self.assertIn("failed after 1 committed", state["log"])
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 4)
        with patch.object(self.db, "hourly_stations", return_value=[]):
            self.worker.start("isel", background=False)
        self.assertIn("No available hourly weather", self.worker.state()["log"])
        with self.assertRaises(ValueError):
            self.worker.start("unknown", background=False)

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
        with patch.object(app.flowmorrow_hourly_weather, "start", return_value=True) as launch:
            self.assertEqual(start(1, "gail")[1:],
                             (False, False))
            launch.assert_called_once_with("gail")
        manager.guard.acquire()
        try:
            self.assertIn("Wait", start(1, "gail")[0])
        finally:
            manager.guard.release()

    def test_missing_ranges_include_history_internal_gaps_and_tail_but_not_nulls(self):
        self.worker._publish(chunk())
        first, last = START - timedelta(hours=1), START + timedelta(hours=3)
        gaps = self.db.missing_hourly_weather_ranges("geosphere:9", "rr", first, last)
        expected = [first, START + timedelta(hours=1), last]
        self.assertEqual(gaps, [
            {"first_hour": stamp.replace(tzinfo=None), "last_hour": stamp.replace(tzinfo=None)}
            for stamp in expected
        ])
        self.assertEqual(self.db.missing_hourly_weather_ranges(
            "geosphere:10", "rr", first, last),
            [{"first_hour": first.replace(tzinfo=None), "last_hour": last.replace(tzinfo=None)}])
        self.assertEqual(self.db.missing_hourly_weather_ranges(
            "geosphere:9", "rr", START, START), [])

    def test_automatic_window_always_starts_in_1981_and_includes_unchecked_stations(self):
        now = utc_timestamp("2026-03-04T12:34:56Z")
        self.db.save_stations([station("1"), weather_station(9), weather_station(10)], "gail")
        self.db.save_stations([weather_station(9), weather_station(11)], "isel")
        self.db.apply_hourly_selection(["geosphere:9"], "gail", kind="weather")
        self.db.execute("""
            INSERT INTO hourly_series (id, station_id, parameter, time_basis) VALUES
                ('water', '1', 'discharge', 'unspecified wall-clock'),
                ('other-river', 'geosphere:11', 'air_temperature', 'UTC'),
                ('unchecked', 'geosphere:10', 'air_temperature', 'UTC')
        """)
        self.db.execute("""
            INSERT INTO hourly_observations (series_id, observed_at, value) VALUES
                ('water', '1950-01-01', 1), ('other-river', '1960-01-01', 1)
        """)
        with patch("flowmorrow.hourly_weather.datetime", wraps=datetime) as clock, patch.object(
            self.worker, "_run"
        ) as run:
            clock.now.return_value = now
            for saved in (None, "2020-01-01", "1970-01-01"):
                if saved:
                    self.db.execute("DELETE FROM hourly_observations WHERE series_id='unchecked'")
                    self.db.execute("INSERT INTO hourly_observations "
                                    "(series_id, observed_at, value) VALUES ('unchecked', ?, 1)",
                                    [saved])
                self.worker.start("gail", background=False)
                self.assertEqual(run.call_args.args[1:],
                                 (EARLIEST_HOUR, now.replace(minute=0, second=0, microsecond=0)))
                self.assertEqual({s["id"] for s in run.call_args.args[0]},
                                 {"geosphere:9", "geosphere:10"})
                # The mocked runner does not execute its normal finally block.
                self.guard.release()

    def test_empty_chunks_continue_through_all_gaps_and_are_retried_without_archiving(self):
        saved = response()
        saved["timestamps"] = [(START + timedelta(hours=h)).isoformat() for h in (2, 4)]
        self.worker._publish(chunk(saved))
        # All stations must sync even with no checked stations.
        self.db.apply_hourly_selection([], "gail", kind="weather")
        metadata = deepcopy(METADATA)
        last = START + timedelta(hours=6)
        metadata["end_time"] = metadata["stations"][0]["valid_to"] = last.isoformat()
        calls = []

        def get(url, **kwargs):
            if url.endswith("/metadata"):
                return httpx.Response(200, json=metadata)
            params = kwargs["params"]
            stamp = utc_timestamp(params["start"])
            self.assertEqual(params["end"], params["start"])
            calls.append(stamp)
            if stamp == START:
                data = {"type": "FeatureCollection", "features": [], "timestamps": []}
            else:
                data = response()
                data["timestamps"] = [] if stamp == START + timedelta(hours=3) else [stamp.isoformat()]
                for product in data["features"][0]["properties"]["parameters"].values():
                    product["data"] = [] if not data["timestamps"] else product["data"][:1]
            return httpx.Response(200, json=data,
                                  request=httpx.Request("GET", url, params=params))

        self.worker.client_factory = HourlyWeatherClient
        with patch.object(HourlyWeatherClient, "get", side_effect=get), patch(
            "flowmorrow.providers.hourly_weather.POINT_BUDGET", 4
        ):
            self.worker.start("gail", background=False)
            self.assertEqual(calls, [START + timedelta(hours=h) for h in (0, 1, 3, 5, 6)])
            state = self.worker.state()
            self.assertEqual(state["log"].count("empty response for"), 2)
            self.assertIn("left eligible for retry; continuing", state["log"])
            self.assertIn(f"available coverage {START.isoformat()} to {last.isoformat()}", state["log"])
            self.assertIn("completed 3 chunk(s)", state["log"])
            self.assertNotIn("failed", state["log"])
            snapshots = self.db.query("SELECT * FROM hourly_weather_chunks ORDER BY start_at")
            self.assertEqual(len(snapshots), 4)  # Original import plus three nonempty chunks.
            self.assertFalse((Path(self.temp.name) / "hourly").exists())
            calls.clear()
            self.worker.start("gail", background=False)
            self.assertEqual(calls, [START, START + timedelta(hours=3)])
            self.assertEqual(self.db.query(
                "SELECT * FROM hourly_weather_chunks ORDER BY start_at"), snapshots)
            self.assertFalse((Path(self.temp.name) / "hourly").exists())
        self.assertFalse(self.guard.locked())
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 10)
        self.assertEqual(self.db.hourly_enabled_ids("gail"), [])

    def test_gap_sync_is_parameter_specific_retryable_and_preserves_saved_values(self):
        self.worker._publish(chunk())
        self.db.execute("DELETE FROM hourly_observations WHERE series_id LIKE '%:tl' "
                        "AND observed_at=?", [START.replace(tzinfo=None)])
        calls = []

        class FakeClient:
            def coverage(self, sid, start, end):
                return START, START + timedelta(hours=2), PARAMETERS

            def chunks(self, sid, start, end, codes=None):
                calls.append((start, end, codes))
                data = response()
                data["timestamps"] = [start.isoformat()]
                for product in data["features"][0]["properties"]["parameters"].values():
                    product["data"] = [99]
                downloaded = chunk(data)
                downloaded["start"], downloaded["end"] = start, end
                downloaded["values"] = {code: downloaded["values"][code] for code in codes}
                yield downloaded

            def close(self):
                pass

        self.worker.client_factory = FakeClient
        self.worker.start("gail", background=False)
        self.assertEqual(calls, [
            (START, START + timedelta(hours=1), ["tl"]),
            (START + timedelta(hours=1), START + timedelta(hours=1), ["rr"]),
        ])
        # The response omitted hour 1 for temperature: retry only that missing hour.
        calls.clear()
        self.worker.start("gail", background=False)
        self.assertEqual(calls, [(START + timedelta(hours=1), START + timedelta(hours=1), ["tl"])])
        calls.clear()
        self.worker.start("gail", background=False)
        self.assertEqual(calls, [])
        self.assertIn("up to date", self.worker.state()["log"])
        self.assertEqual(self.db.query(
            "SELECT value FROM hourly_observations WHERE series_id LIKE '%:rr' ORDER BY observed_at"),
            [{"value": 0.0}, {"value": 99.0}, {"value": None}])

    def test_sync_does_not_stage_files(self):
        with patch.object(Path, "write_bytes", side_effect=AssertionError("No file writes")), patch(
            "os.replace", side_effect=AssertionError("No file replacement")
        ):
            self.worker._publish(chunk())
        self.assertEqual(len(self.db.query("SELECT * FROM hourly_observations")), 4)
        self.assertFalse((Path(self.temp.name) / "hourly").exists())

    def test_archive_migration_preserves_data_and_removes_only_generated_weather_files(self):
        self.worker._publish(chunk())
        old_values = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        old_series = self.db.query("SELECT * FROM hourly_series ORDER BY id")
        old_chunks = self.db.query("SELECT * FROM hourly_weather_chunks")
        raw = Path(self.temp.name) / "hourly/weather/raw"
        raw.mkdir(parents=True)
        generated = [raw / ("a" * 64 + ".json"), raw / ("b" * 64 + ".json"),
                     raw / ("c" * 32 + ".tmp")]
        for path in generated:
            path.write_bytes(b"old weather archive")
        discharge = Path(self.temp.name) / "hourly/extracted/station-discharge-hourly.csv"
        discharge.parent.mkdir()
        discharge.write_bytes(b"keep discharge")
        daily = self.db.archives / ("d" * 64 + ".json")
        daily.write_bytes(b"keep daily")
        unrelated = raw / "notes.json"
        unrelated.write_bytes(b"keep unrelated")
        # A legacy path must never be treated as permission to delete outside raw/.
        self.db.execute("ALTER TABLE hourly_weather_chunks ADD COLUMN archive_path VARCHAR")
        self.db.execute("UPDATE hourly_weather_chunks SET archive_path=?", [str(discharge)])
        self.db.close()
        for _ in range(2):
            self.db = Database(self.temp.name)
            self.addCleanup(self.db.close)
            self.assertEqual(self.db.query(
                "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"), old_values)
            self.assertEqual(self.db.query("SELECT * FROM hourly_series ORDER BY id"), old_series)
            self.assertEqual(self.db.query("SELECT * FROM hourly_weather_chunks"), old_chunks)
            self.assertTrue(all(not path.exists() for path in generated))
            self.assertEqual(discharge.read_bytes(), b"keep discharge")
            self.assertEqual(daily.read_bytes(), b"keep daily")
            self.assertEqual(unrelated.read_bytes(), b"keep unrelated")
            self.db.close()

    def test_cleanup_failure_keeps_readings_and_retries_after_restart(self):
        self.worker._publish(chunk())
        raw = Path(self.temp.name) / "hourly/weather/raw"
        raw.mkdir(parents=True)
        archive = raw / ("a" * 64 + ".json")
        archive.write_bytes(b"old weather archive")
        old_values = self.db.query("SELECT * FROM hourly_observations ORDER BY series_id, observed_at")
        self.db.close()
        with patch.object(Path, "unlink", side_effect=PermissionError("file in use")):
            with self.assertWarnsRegex(UserWarning, "will retry on next startup"):
                self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertTrue(archive.exists())
        self.assertEqual(self.db.query(
            "SELECT * FROM hourly_observations ORDER BY series_id, observed_at"), old_values)
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertFalse(archive.exists())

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

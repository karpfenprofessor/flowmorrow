"""Offline weather discovery, parsing, storage, sync and UI contracts."""

from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dash import no_update
import httpx
from shapely.geometry import Polygon

from flowmorrow.app import create_app
from flowmorrow.app.views import chart, station_map
from flowmorrow.providers.catchment import CatchmentClient
from flowmorrow.providers.ehyd import EhydClient
from flowmorrow.providers.geosphere import BASE, DATASET, PRODUCTS, GeosphereClient, parse_history
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_app import find
from test_history import FakeClient, station


def metadata_station(sid=1, **overrides):
    return dict({
        "id": sid, "name": f"Weather {sid}", "type": "INDIVIDUAL", "group_id": None,
        "lon": 13.0, "lat": 46.6, "altitude": 1000, "is_active": True,
        "valid_from": "1980-01-01T00:00:00+00:00",
        "valid_to": "2100-12-31T00:00:00+00:00",
    }, **overrides)


def metadata():
    parameters = []
    for code, (_parameter, unit) in PRODUCTS.items():
        parameters.extend([
            {"name": code, "unit": unit, "description": "Provider observation window"},
            {"name": code + "_flag", "unit": "code"},
        ])
    return {
        "stations": [metadata_station()],
        "parameters": parameters, "end_time": "2024-01-03T00:00:00",
        "code_lists": {"q21": [{"key": 10, "value": "automatically checked"}]},
    }


def weather_station(sid=1, **overrides):
    return dict(
        id=f"geosphere:{sid}", name=f"Weather {sid}", kind="weather", provider="geosphere",
        watercourse="", lon=13.0, lat=46.6, closed=False,
        metadata=metadata_station(sid, **overrides),
    )


def descriptor(code="rr"):
    client = GeosphereClient()
    try:
        client._metadata = metadata()
        return next(s for s in client.series("geosphere:1") if s["source_parameter"] == code)
    finally:
        client.close()


def history_body(series=None, values=None, flags=None):
    series = series or descriptor()
    values = [-1, None, 2.5] if values is None else values
    flags = [10, None, 0] if flags is None else flags
    code = series["source_parameter"]
    response = {
        "type": "FeatureCollection",
        "timestamps": [f"2024-01-{i + 1:02d}T00:00+00:00" for i in range(len(values))],
        "features": [{"properties": {
            "station": int(series["station_id"].split(":")[-1]),
            "parameters": {
                code: {"unit": series["unit"], "data": values},
                code + "_flag": {"unit": "code", "data": flags},
            },
        }}],
    }
    return json.dumps({
        "dataset": DATASET, "station_id": series["station_id"], "parameters": [code],
        "station": series["station"], "parameter_metadata": {code: series["parameter_metadata"]},
        "quality_codes": series["quality_codes"],
        "responses": [{"url": BASE, "body": json.dumps(response)}],
    }).encode()


class FakeWeatherClient(FakeClient):
    catalog_version = 2
    discovered_kinds = ["water", "weather"]
    discovery_errors = []

    def __init__(self):
        super().__init__()
        self.weather_series = descriptor()
        self.weather_body = history_body(self.weather_series)

    def discover(self, river="gail"):
        return super().discover(river) + [weather_station()]

    def series(self, sid):
        return [self.weather_series] if sid == "geosphere:1" else super().series(sid)

    def download(self, series):
        if series["station_id"].startswith("geosphere:"):
            return self.weather_body
        return super().download(series)


class WeatherProviderTests(unittest.TestCase):
    def test_metadata_discovery_is_spatial_and_excludes_closed_stations(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        data = metadata()
        data["stations"] += [
            metadata_station(2, lon=15), metadata_station(3, is_active=False, group_id=1),
            metadata_station(4, lon=12, group_id=1), metadata_station(5, lon=None),
        ]
        response = Mock(json=Mock(return_value=data))
        basin = Polygon([(12, 46), (14, 46), (14, 47), (12, 47)])
        with patch.object(client, "get", return_value=response) as get:
            stations = client.discover(basin=basin)
            products = client.series("geosphere:1")
        get.assert_called_once_with(BASE + "/metadata")
        self.assertEqual([s["id"] for s in stations], ["geosphere:1", "geosphere:4"])
        self.assertEqual(client.unavailable_station_ids, ["geosphere:3"])
        self.assertFalse(stations[1]["closed"])
        self.assertEqual(stations[1]["metadata"]["group_id"], 1)
        self.assertEqual({s["parameter"] for s in products}, {
            "air_temperature", "fresh_snow", "precipitation", "snow_depth",
            "air_temperature_min", "air_temperature_max",
        })
        self.assertTrue(all(s["frequency"] == "daily" for s in products))
        self.assertEqual(products[0]["end"], "2024-01-03")

    def test_partial_provider_failure_is_reported_without_losing_other_results(self):
        client = CatchmentClient()
        self.addCleanup(client.close)
        basin = Polygon([(12, 46), (14, 46), (14, 47), (12, 47)])
        with patch.object(client, "catchment", return_value=basin), \
             patch.object(EhydClient, "discover", return_value=[station()]), \
             patch.object(client.weather, "discover", side_effect=ValueError("weather offline")):
            self.assertEqual(client.discover(), [station()])
        self.assertEqual(client.discovered_kinds, ["water"])
        self.assertIn("weather offline", client.discovery_errors[0])

    def test_closed_weather_station_cannot_offer_series(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        client._metadata = metadata()
        client._metadata["stations"][0]["is_active"] = False
        with self.assertRaisesRegex(ValueError, "closed"):
            client.series("geosphere:1")

    def test_request_chunks_are_bounded_contiguous_and_original_responses_retained(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        client._metadata = metadata()
        # Extra source parameters must never make it into download requests.
        for code in ("sh_manu", "rf_mittel", "vv_mittel", "so_h", "cglo_j"):
            client._metadata["parameters"] += [{"name": code}, {"name": code + "_flag"}]
        product = descriptor()
        calls = []

        def get(url, params):
            calls.append(params)
            return Mock(url="https://example.test/request", text='{"original": "body"}')

        with patch.object(client, "get", side_effect=get):
            envelope = json.loads(client.download(product))
        self.assertEqual(len(calls), 9)
        self.assertEqual(calls[0]["start"], "1980-01-01T00:00")
        self.assertEqual(calls[0]["end"], "1984-12-31T00:00")
        self.assertEqual(calls[1]["start"], "1985-01-01T00:00")
        self.assertEqual(calls[-1]["end"], "2024-01-03T00:00")
        self.assertTrue(all("rr,rr_flag" in c["parameters"] for c in calls))
        expected = {name for code in ("rr", "tl_mittel", "sh", "shneu_manu", "tlmin", "tlmax")
                    for name in (code, code + "_flag")}
        self.assertTrue(all(set(c["parameters"].split(",")) == expected for c in calls))
        self.assertEqual(envelope["responses"][0]["body"], '{"original": "body"}')
        with patch.object(client, "get") as get:
            self.assertEqual(json.loads(client.download(dict(product, source_parameter="tlmin"))), envelope)
        get.assert_not_called()

    def test_rate_limit_retries_respect_wait_time_without_live_requests(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        request = httpx.Request("GET", BASE)
        limited = httpx.Response(429, request=request, headers={"retry-after": "1"})
        error = httpx.HTTPStatusError("Rate limited", request=request, response=limited)
        success = httpx.Response(200, request=request)
        with patch.object(EhydClient, "get", side_effect=[error, success]) as get, \
             patch("flowmorrow.providers.geosphere.time.monotonic", return_value=0), \
             patch("flowmorrow.providers.geosphere.time.sleep") as sleep:
            self.assertIs(client.get(BASE), success)
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_hourly_limit_does_not_block_worker_for_an_hour(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        request = httpx.Request("GET", BASE)
        limited = httpx.Response(429, request=request, headers={
            "retry-after": "3600", "x-ratelimit-remaining-hour": "0"})
        error = httpx.HTTPStatusError("Rate limited", request=request, response=limited)
        with patch.object(EhydClient, "get", side_effect=error), \
             patch("flowmorrow.providers.geosphere.time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "hourly request limit"):
                client.get(BASE)
        sleep.assert_not_called()

    def test_failed_batch_is_not_repeated_for_every_parameter(self):
        client = GeosphereClient()
        self.addCleanup(client.close)
        client._metadata = metadata()
        product = descriptor()
        with patch.object(client, "get", side_effect=RuntimeError("Network unavailable")) as get:
            with self.assertRaisesRegex(RuntimeError, "Network unavailable"):
                client.download(product)
            with self.assertRaisesRegex(RuntimeError, "Network unavailable"):
                client.download(dict(product, source_parameter="tlmin"))
        self.assertEqual(get.call_count, 1)

    def test_dry_snow_and_temperature_codes_preserve_raw_values_and_flags(self):
        for code in ("rr", "sh", "shneu_manu", "tlmin"):
            with self.subTest(code=code):
                product = descriptor(code)
                parsed = parse_history(history_body(product), product)
                self.assertEqual(parsed.observations[0], (
                    date(2024, 1, 1), -1 if code == "tlmin" else 0))
                self.assertIsNone(parsed.observations[1][1])
                self.assertEqual(parsed.source_values[date(2024, 1, 1)], -1)
                self.assertEqual(parsed.quality_flags[date(2024, 1, 1)], "10")
                self.assertEqual(parsed.quality_flags[date(2024, 1, 3)], "0")

    def test_null_only_series_is_valid_but_not_usable(self):
        product = descriptor()
        parsed = parse_history(history_body(product, [None] * 3), product)
        self.assertTrue(all(value is None for _, value in parsed.observations))

    def test_quality_flag_errors_include_value_type_date_and_source_parameter(self):
        product = descriptor("sh")
        for flag in (20.5, "20", True, False, float("nan"), float("inf"), float("-inf"), [], {}):
            with self.subTest(flag=flag), self.assertRaises(ValueError) as error:
                parse_history(history_body(product, flags=[10, flag, 0]), product)
            self.assertEqual(
                str(error.exception),
                f"Invalid weather quality flag: {flag!r} (type: {type(flag).__name__}) "
                "on 2024-01-02 for sh_flag; "
                "expected an integer, a finite whole-number float, or null",
            )

    def test_integer_and_integral_float_flags_are_equivalent_for_all_weather_parameters(self):
        for code in PRODUCTS:
            product = descriptor(code)
            for flag in (0, 0.0, 10, 10.0, 20, 20.0, None):
                with self.subTest(code=code, flag=flag):
                    body = history_body(product, flags=[flag, None, 0])
                    parsed = parse_history(body, product)
                    self.assertEqual(parsed.quality_flags[date(2024, 1, 1)],
                                     str(int(flag)) if flag is not None else None)
                    self.assertIsNone(parsed.quality_flags[date(2024, 1, 2)])

    def test_measurement_errors_include_value_type_date_and_source_parameter(self):
        product = descriptor()
        with self.assertRaises(ValueError) as error:
            parse_history(history_body(product, values=[-1, "bad", 2.5]), product)
        self.assertEqual(
            str(error.exception),
            "Invalid weather measurement: 'bad' (type: str) on 2024-01-02 for rr; "
            "expected a finite number or null",
        )

    def test_malformed_responses_fail_before_import(self):
        product = descriptor()
        original = json.loads(history_body(product))
        for fault in ("station", "unit", "flags", "dates", "nan", "bool", "missing_flag"):
            with self.subTest(fault=fault):
                envelope = deepcopy(original)
                data = json.loads(envelope["responses"][0]["body"])
                props = data["features"][0]["properties"]
                if fault == "station":
                    props["station"] = 2
                elif fault == "unit":
                    props["parameters"]["rr"]["unit"] = "cm"
                elif fault == "flags":
                    props["parameters"]["rr_flag"]["data"] = []
                elif fault == "dates":
                    data["timestamps"][1] = data["timestamps"][0]
                elif fault == "nan":
                    props["parameters"]["rr"]["data"][0] = float("nan")
                elif fault == "bool":
                    props["parameters"]["rr"]["data"][0] = True
                else:
                    del props["parameters"]["rr_flag"]
                envelope["responses"][0]["body"] = json.dumps(data)
                with self.assertRaises((ValueError, KeyError)):
                    parse_history(json.dumps(envelope).encode(), product)
        with self.assertRaises(ValueError):
            parse_history(b"<html>Error</html>", product)


class WeatherStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.client = FakeWeatherClient()
        self.manager = SyncManager(self.db, lambda: self.client)
        self.manager.discover_now()

    def callback(self, app, output):
        return next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                    if output in key)

    def test_mixed_sync_is_idempotent_namespaced_and_preserves_quality_and_archives(self):
        self.manager.apply_selection(["1", "geosphere:1"])
        self.manager.sync_now()
        self.manager.sync_now()
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 7)
        self.assertEqual(len(list(self.db.archives.glob("*.csv"))), 1)
        archives = list(self.db.archives.glob("*.json"))
        self.assertEqual(len(archives), 1)
        self.assertNotIn(":", archives[0].name)
        row = self.db.query("""
            SELECT value, source_value, quality_flag FROM observations
            WHERE series_id=? AND day='2024-01-01'
        """, [self.client.weather_series["id"]])[0]
        self.assertEqual(row, {"value": 0.0, "source_value": -1.0, "quality_flag": "10"})
        statuses = {s["id"]: s["status"] for s in self.db.stations()}
        self.assertEqual(statuses["geosphere:1"], "synced")
        self.assertEqual(statuses["1"], "synced")
        self.assertEqual(self.db.default_range()[1], "2023-12-31")  # Water remains the default.

    def test_weather_only_sync_sets_a_default_chart_range(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        self.assertEqual(self.db.default_range()[1], "2024-01-03")
        rows = self.db.chart_series(["geosphere:1"], "precipitation", "2024-01-01", "2024-01-03")
        figure = chart(rows, "precipitation", "2024-01-01", "2024-01-03")
        self.assertEqual(list(figure.data[0].y), [0, None, 2.5])
        self.assertEqual(figure.layout.yaxis.title.text, "mm")

    def test_quality_revisions_and_absent_dates_merge_without_deleting_old_values(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        self.client.weather_body = history_body(self.client.weather_series, [-1], [20])
        self.manager.sync_now()
        self.assertEqual(self.db.query("""
            SELECT quality_flag FROM observations WHERE series_id=? ORDER BY day
        """, [self.client.weather_series["id"]]), [
            {"quality_flag": "20"}, {"quality_flag": None}, {"quality_flag": "0"},
        ])
        self.assertEqual(self.db.query("""
            SELECT inserted, updated FROM sync_items WHERE series_id IS NOT NULL
            ORDER BY started_at DESC LIMIT 1
        """)[0], {"inserted": 0, "updated": 1})
        self.assertEqual(len(list(self.db.archives.glob("*.json"))), 1)

    def test_failed_weather_sync_keeps_existing_values_and_raw_archive(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        archive = next(self.db.archives.glob("*.json"))
        original = archive.read_bytes()
        self.client.weather_body = b"<html>temporary error</html>"
        self.manager.sync_now()
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 3)
        self.assertEqual(self.db.query("SELECT status FROM sync_runs ORDER BY started_at DESC LIMIT 1")[0]["status"],
                         "partial")

    def test_detailed_validation_error_is_saved_and_displayed_in_sync_log(self):
        self.client.weather_series = descriptor("sh")
        self.client.weather_body = history_body(self.client.weather_series, flags=[10, 20.5, 0])
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        expected = (
            "Invalid weather quality flag: 20.5 (type: float) on 2024-01-02 for sh_flag; "
            "expected an integer, a finite whole-number float, or null"
        )
        item = self.db.query("SELECT error FROM sync_items WHERE status='failed'")[0]
        self.assertEqual(item["error"], expected)
        app = create_app(self.db, self.manager)
        result = self.callback(app, "sync-details.children")(0, None, "gail", [], None, None, 0)
        self.assertIn("Weather 1 (GeoSphere 1) / Snow depth (daily, cm): failed", result[5])
        self.assertIn(f"Error: {expected}", result[5])
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 0)

    def test_integral_float_flags_sync_and_preserve_raw_archive_without_false_revisions(self):
        self.client.weather_body = history_body(self.client.weather_series, flags=[20.0, None, 0.0])
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        self.assertEqual(self.db.query("SELECT status FROM sync_runs")[0]["status"], "success")
        self.assertEqual(self.db.query("""
            SELECT quality_flag FROM observations ORDER BY day
        """), [{"quality_flag": "20"}, {"quality_flag": None}, {"quality_flag": "0"}])
        archive = next(self.db.archives.glob("*.json"))
        self.assertEqual(archive.read_bytes(), self.client.weather_body)
        envelope = json.loads(archive.read_bytes())
        response = json.loads(envelope["responses"][0]["body"])
        flag = response["features"][0]["properties"]["parameters"]["rr_flag"]["data"][0]
        self.assertIsInstance(flag, float)
        self.assertEqual(flag, 20.0)

        # A provider formatting change from 20.0 to 20 is not a quality revision.
        self.client.weather_body = history_body(self.client.weather_series, flags=[20, None, 0])
        self.manager.sync_now()
        self.assertEqual(self.db.query("""
            SELECT status, inserted, updated FROM sync_items WHERE series_id IS NOT NULL
            ORDER BY started_at DESC LIMIT 1
        """)[0], {"status": "success", "inserted": 0, "updated": 0})

    def test_shared_archive_is_retained_until_every_series_moves_to_new_snapshot(self):
        rain = self.client.weather_series
        temperature = descriptor("tlmin")
        products = [rain, temperature]
        original_series = self.client.series
        self.client.series = lambda sid: products if sid == "geosphere:1" else original_series(sid)

        def batch(rain_values, temperature_values):
            envelope = json.loads(history_body(rain, rain_values))
            other = json.loads(history_body(temperature, temperature_values))
            envelope["parameters"] += other["parameters"]
            envelope["parameter_metadata"].update(other["parameter_metadata"])
            data = json.loads(envelope["responses"][0]["body"])
            data["features"][0]["properties"]["parameters"].update(
                json.loads(other["responses"][0]["body"])["features"][0]["properties"]["parameters"])
            envelope["responses"][0]["body"] = json.dumps(data)
            return json.dumps(envelope).encode()

        self.client.weather_body = batch([-1, None, 2.5], [-2, None, 3])
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        original_archive = next(self.db.archives.glob("*.json"))
        paths = self.db.query("SELECT archive_path FROM series WHERE station_id='geosphere:1'")
        self.assertEqual(len({s["archive_path"] for s in paths}), 1)
        self.client.weather_body = batch([-1, None, 4], [-3, None, 4])
        import_values = self.db.import_values

        def fail_temperature(series, *args):
            if series["source_parameter"] == "tlmin":
                raise ValueError("Simulated storage error")
            return import_values(series, *args)

        with patch.object(self.db, "import_values", side_effect=fail_temperature):
            self.manager.sync_now()
        self.assertTrue(original_archive.exists())
        self.assertEqual(len(list(self.db.archives.glob("*.json"))), 2)
        self.manager.sync_now()
        self.assertFalse(original_archive.exists())
        self.assertEqual(len(list(self.db.archives.glob("*.json"))), 1)
        paths = self.db.query("SELECT archive_path FROM series WHERE station_id='geosphere:1'")
        self.assertTrue(all(Path(s["archive_path"]).exists() for s in paths))

    def test_null_only_measurements_are_unavailable_not_failed_or_synced(self):
        self.client.weather_body = history_body(self.client.weather_series, [None] * 3)
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        weather = next(s for s in self.db.stations() if s["kind"] == "weather")
        self.assertEqual(weather["status"], "unavailable")
        self.assertEqual(self.db.query("SELECT status FROM sync_runs")[0]["status"], "success")
        self.assertIn("0 series imported", self.db.query("SELECT message FROM sync_runs")[0]["message"])

    def test_scoped_discovery_preserves_other_provider_and_scoped_selection(self):
        self.manager.apply_selection(["1", "geosphere:1"])
        self.db.save_stations([station("2")], kinds=["water"])
        self.assertEqual(self.db.enabled_ids(), ["geosphere:1"])
        self.db.apply_selection(["2"], kind="water")
        self.assertEqual(self.db.enabled_ids(), ["2", "geosphere:1"])
        self.db.apply_selection([], kind="weather")
        self.assertEqual(self.db.enabled_ids(), ["2"])
        self.db.save_stations([], kinds=["weather"])
        self.assertEqual([s["id"] for s in self.db.stations()], ["2"])

    def test_closed_or_catalogue_unavailable_stations_are_not_persisted(self):
        closed = dict(station("3"), closed=True)
        unavailable = dict(weather_station(4), catalog_available=False)
        self.db.save_stations([station("1"), closed, unavailable])
        self.assertEqual(self.db.query("SELECT id FROM stations WHERE id IN ('3', 'geosphere:4')"), [])
        self.assertEqual([s["id"] for s in self.db.stations()], ["1"])

    def test_confirmed_closure_removes_shared_station_and_dependent_data(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        self.db.save_stations([weather_station()], "isel", kinds=["weather"])
        self.db.apply_selection(["geosphere:1"], "isel")
        self.client.unavailable_station_ids = ["geosphere:1"]
        self.client.discover = lambda river: [station()]
        self.manager.discover_now()
        self.assertEqual(self.db.query("SELECT id FROM stations WHERE id='geosphere:1'"), [])
        for table in ("series", "sync_items", "river_stations"):
            self.assertEqual(self.db.query(
                f"SELECT * FROM {table} WHERE station_id='geosphere:1'"), [])
        self.assertEqual(self.db.query("SELECT * FROM observations"), [])
        self.assertEqual(self.db.enabled_ids("isel"), [])

    def test_restart_purges_previously_stored_inactive_stations(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        self.db.execute("UPDATE stations SET catalog_available=false WHERE id='geosphere:1'")
        self.db.execute("UPDATE stations SET closed=true WHERE id='2'")
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.query("SELECT id FROM stations ORDER BY id"), [{"id": "1"}])
        self.assertEqual(self.db.query("SELECT * FROM observations"), [])
        self.assertEqual(self.db.enabled_ids(), [])

    def test_map_uses_blue_and_purple_for_selection_and_small_grey_circles_otherwise(self):
        self.db.save_stations([weather_station(1), weather_station(2)], kinds=["weather"])
        figure = station_map(self.db.stations(), ["1", "geosphere:1"])
        self.assertEqual({trace.name: (trace.marker.color, trace.marker.symbol, trace.marker.size)
                          for trace in figure.data}, {
            "Water · selected": ("#0072B2", "circle", 14),
            "Water · not selected": ("#9ca3af", "circle", 10),
            "Weather · selected": ("#9333EA", "circle", 14),
            "Weather · not selected": ("#9ca3af", "circle", 10),
        })
        self.assertEqual({sid for trace in figure.data for sid in trace.customdata},
                         {"1", "2", "geosphere:1", "geosphere:2"})
        self.assertEqual(sum(len(trace.lat) for trace in figure.data), 4)
        # Draw selected stations last so they stay visible at shared locations.
        self.assertEqual([trace.name for trace in figure.data[-2:]],
                         ["Water · selected", "Weather · selected"])
        for trace in figure.data:
            if trace.name.startswith("Weather"):
                for text in trace.text:
                    self.assertEqual([line.split(": ", 1)[0] for line in text.split("<br>")],
                                     ["Station", "GeoSphere ID", "Status", "Available measurements"])
            else:
                self.assertTrue(all(f"Selection: {trace.name.split(' · ')[1]}" in text
                                    for text in trace.text))

    def test_changing_selection_updates_colour_and_size_but_preserves_map_view(self):
        self.db.save_stations([weather_station(1)], kinds=["weather"])
        before = station_map(self.db.stations(), [])
        after = station_map(self.db.stations(), ["1", "geosphere:1"])
        markers = lambda figure: {sid: (trace.marker.color, trace.marker.size)
                                  for trace in figure.data for sid in trace.customdata}
        self.assertEqual(markers(before), {
            "1": ("#9ca3af", 10), "2": ("#9ca3af", 10), "geosphere:1": ("#9ca3af", 10),
        })
        self.assertEqual(markers(after), {
            "1": ("#0072B2", 14), "2": ("#9ca3af", 10), "geosphere:1": ("#9333EA", 14),
        })
        self.assertEqual(before.layout.map, after.layout.map)
        self.assertEqual(before.layout.uirevision, after.layout.uirevision)

    def test_combined_and_component_histories_cannot_both_be_selected(self):
        self.db.save_stations([weather_station(2, group_id=1)], kinds=["weather"])
        self.db.save_stations([weather_station(1, type="COMBINED"),
                               weather_station(2, group_id=1)], kinds=["weather"])
        self.db.apply_selection(["geosphere:1"], kind="weather")
        with self.assertRaisesRegex(ValueError, "combined weather history"):
            self.db.apply_selection(["geosphere:1", "geosphere:2"], kind="weather")
        self.assertEqual(self.db.enabled_ids(), ["geosphere:1"])
        self.db.apply_selection(["geosphere:2"], kind="weather")
        self.assertEqual(self.db.enabled_ids(), ["geosphere:2"])

    def test_tables_share_columns_and_callbacks_preserve_other_selections(self):
        app = create_app(self.db, self.manager)
        water_table = find(app.layout, "sync-stations-table")
        weather_table = find(app.layout, "weather-stations-table")
        self.assertEqual([c["id"] for c in water_table.columns],
                         [c["id"] for c in weather_table.columns])
        panel = find(app.layout, "historical-tabs").children[0].children[0].children[1]
        self.assertLess(panel.children.index(water_table), panel.children.index(weather_table))
        heading = next(i for i, child in enumerate(panel.children)
                       if getattr(child, "children", None) == "Weather Stations in the Catchment Area")
        self.assertEqual(type(panel.children[heading - 1]).__name__, "Br")
        self.assertEqual(weather_table.row_selectable, "multi")
        self.assertEqual(weather_table.selected_row_ids, [])
        stations = self.db.stations()
        water_rows = self.callback(app, "sync-stations-table.data")(stations)[0]
        weather_rows = self.callback(app, "weather-stations-table.data")(stations)[0]
        self.assertEqual(len(water_rows), 2)
        self.assertEqual(len(weather_rows), 1)
        self.assertIn("Individual station", weather_rows[0]["watercourse"])
        self.callback(app, "selection-status.children")(["gail:1"], stations, "gail", water_rows)
        result = self.callback(app, "weather-selection-status.children")(
            ["gail:geosphere:1"], stations, "gail", weather_rows)
        self.assertEqual(result, "")
        self.assertEqual(self.db.enabled_ids(), ["1", "geosphere:1"])
        self.callback(app, "selection-status.children")([], stations, "gail", water_rows)
        self.assertEqual(self.db.enabled_ids(), ["geosphere:1"])
        result = self.callback(app, "weather-selection-status.children")(
            [], stations, "isel", weather_rows)
        self.assertIs(result, no_update)
        self.assertEqual(self.db.enabled_ids(), ["geosphere:1"])

    def test_weather_map_and_chart_are_connected_to_the_new_table(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        app = create_app(self.db, self.manager)
        stations = self.db.stations()
        figure = self.callback(app, "station-map.figure")(
            stations, [], "gail", ["gail:geosphere:1"])
        weather = next(trace for trace in figure.data if trace.name == "Weather · selected")
        self.assertEqual(list(weather.customdata), ["geosphere:1"])
        station = next(s for s in stations if s["id"] == "geosphere:1")
        self.assertEqual(weather.text[0], (
            f"Station: {station['name']}<br>GeoSphere ID: 1"
            f"<br>Status: {station['status']}"
            f"<br>Available measurements: {station.get('measurements') or 'not verified'}"
        ))
        result, _label = self.callback(app, "discharge-chart.figure")(
            [], "precipitation", "2024-01-01", "2024-01-03",
            {"river": "gail", "latest": "2024-01-03"}, stations, "gail", ["gail:geosphere:1"])
        self.assertEqual(len(result.data), 1)
        self.assertEqual(list(result.data[0].y), [0, None, 2.5])

    def test_upgrade_discovers_weather_once_without_resetting_water_selections(self):
        self.db.execute("UPDATE discovery_runs SET catalog_version=1")
        self.db.apply_selection(["1"])
        manager = SyncManager(self.db, FakeWeatherClient)
        self.assertTrue(manager.start_discovery(automatic=True))
        self.assertTrue(manager.guard.acquire(timeout=10))
        manager.guard.release()
        self.assertEqual(self.db.enabled_ids(), ["1"])
        self.assertFalse(manager.start_discovery(automatic=True))

    def test_weather_storage_and_selections_survive_restart(self):
        self.manager.apply_selection(["geosphere:1"])
        self.manager.sync_now()
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.enabled_ids(), ["geosphere:1"])
        self.assertEqual(self.db.query("""
            SELECT quality_flag FROM observations WHERE day='2024-01-01'
        """)[0]["quality_flag"], "10")

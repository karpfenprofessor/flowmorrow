from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from flowmorrow.app import create_app
from flowmorrow.providers.weather_forecast import fetch_forecast
from flowmorrow.storage.database import Database


def response(request):
    return httpx.Response(200, json={
        "reference_time": "2026-10-25T00:00Z",
        "timestamps": ["2026-10-25T00:00Z", "2026-10-25T01:00Z"],
        "features": [{"properties": {"parameters": {
            "tp": {"data": [None, 0]}, "2t": {"data": [10, 11]},
        }}}],
    })


class ForecastTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(directory.name)
        self.addCleanup(self.db.close)
        self.stations = [
            dict(id=name, name=name, lat=47, lon=13, closed=False, metadata={},
                 watercourse="", kind="weather") for name in ("A", "B")
        ]
        for river in ("gail", "isel"):
            self.db.save_stations(self.stations, river)
            self.db.apply_selection(["A", "B"], river)
        app = create_app(self.db)
        callback = next(item for item in app.callback_map.values()
                        if item["inputs"] == [{"id": "forecast-sync", "property": "n_clicks"}])
        self.sync = callback["callback"].__wrapped__
        display_key = next(k for k in app.callback_map if "forecast-cards.children" in k)
        self.display = app.callback_map[display_key]["callback"].__wrapped__

    def test_selected_cards_overwrite_and_navigation(self):
        calls = []

        def serve(request):
            calls.append(request)
            return response(request)

        client = httpx.Client(transport=httpx.MockTransport(serve))
        with patch("flowmorrow.providers.weather_forecast.httpx.Client", return_value=client):
            cards, _, disabled, _ = self.display("gail", "forecast", "weather", None)
            self.assertEqual(len(cards), 2)
            self.assertFalse(disabled)
            self.sync(0, "isel")
            self.assertFalse(calls)
            with patch("flowmorrow.app.weather.set_props") as notify:
                self.sync(1, "gail")
            result = notify.call_args.args[1]["data"]
        self.assertEqual(result["error"], "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].url.params["lat_lon"], "47.0,13.0")
        cards, _, _, _ = self.display("gail", "forecast", "weather", result)
        bars = cards[0].children[1].figure.data[0]
        self.assertEqual(list(bars.y), [None, 0])
        self.assertNotEqual(bars.x[0], bars.x[1])  # Repeated local hour.
        self.assertEqual(self.db.weather_forecast("isel"), (None, []))
        self.db.apply_selection(["B"], "gail")
        with httpx.Client(transport=httpx.MockTransport(response)) as client:
            run, rows = fetch_forecast(self.stations, client)
        self.db.replace_weather_forecast("isel", run, rows)
        self.db.replace_weather_forecast("gail", run, rows[2:])
        self.assertEqual(len(self.db.weather_forecast("gail")[1]), 2)
        self.assertEqual(len(self.db.weather_forecast("isel")[1]), 4)

    def test_missing_location_keeps_previous_snapshot(self):
        with httpx.Client(transport=httpx.MockTransport(response)) as client:
            self.db.replace_weather_forecast("gail", *fetch_forecast(self.stations, client))
        before = self.db.weather_forecast("gail")
        self.db.execute("UPDATE stations SET lon=14 WHERE id='B'")

        def partial(request):
            if request.url.params["lat_lon"].endswith(",14.0"):
                return httpx.Response(200, json={"features": []})
            return response(request)

        client = httpx.Client(transport=httpx.MockTransport(partial))
        with patch("flowmorrow.providers.weather_forecast.httpx.Client", return_value=client):
            with patch("flowmorrow.app.weather.set_props") as notify:
                self.sync(1, "gail")
            result = notify.call_args.args[1]["data"]
        self.assertIn("failed", result["error"])
        self.assertEqual(self.db.weather_forecast("gail"), before)
        self.assertEqual(self.display("isel", "forecast", "weather", result)[3], "")

    def test_slow_station_retried_without_restarting_load(self):
        requests = []
        self.db.execute("UPDATE stations SET lon=14 WHERE id='B'")

        def slow(request):
            point = request.url.params["lat_lon"]
            requests.append(point)
            if len(requests) == 2:
                raise httpx.ReadTimeout("slow model", request=request)
            return response(request)

        client = httpx.Client(transport=httpx.MockTransport(slow))
        with patch("flowmorrow.providers.ehyd.httpx.Client", return_value=client) as factory:
            with patch("flowmorrow.app.weather.set_props") as notify:
                self.sync(1, "gail")
        self.assertEqual(factory.call_args.kwargs["timeout"], 90)
        self.assertEqual(requests, ["47.0,13.0", "47.0,14.0", "47.0,14.0"])
        self.assertEqual(notify.call_args.args[1]["data"]["error"], "")
        before = self.db.weather_forecast("gail")
        self.assertEqual(len(before[1]), 4)
        with patch("flowmorrow.providers.geosphere.GeosphereClient.get",
                   side_effect=httpx.ConnectTimeout("unreachable")) as get:
            with patch("flowmorrow.app.weather.set_props") as notify:
                self.sync(2, "gail")
        self.assertEqual(get.call_count, 2)
        self.assertIn("timed out twice for A", notify.call_args.args[1]["data"]["error"])
        self.assertEqual(self.db.weather_forecast("gail"), before)

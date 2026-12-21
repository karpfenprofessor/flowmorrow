"""GeoSphere's hourly point forecast at selected station coordinates."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from math import isfinite

import httpx

from flowmorrow.providers.geosphere import GeosphereClient

URL = "https://dataset.api.hub.geosphere.at/v1/timeseries/forecast/nwp-v2-1h-1km"


def _utc(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("Missing timezone in forecast timestamp")
    return timestamp.astimezone(UTC)


def _parse(payload):
    try:
        run = _utc(payload["reference_time"])
        times = [_utc(t) for t in payload["timestamps"]]
        feature, = payload["features"]
        parameters = feature["properties"]["parameters"]
        precipitation = parameters["tp"]["data"]
        temperature = parameters["2t"]["data"]
        if not times or any(b - a != timedelta(hours=1) for a, b in zip(times, times[1:])):
            raise ValueError("Expected consecutive hourly timestamps")
        hours = list(zip(times, precipitation, temperature, strict=True))
        for _, rain, temp in hours:
            for value in (rain, temp):
                if value is not None and (type(value) not in (int, float) or not isfinite(value)):
                    raise ValueError("Invalid forecast value")
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Incomplete or invalid GeoSphere forecast: {error}") from error
    return run, hours


def fetch_forecast(stations, client):
    # One point per request avoids relying on feature order or matching station
    # coordinates to the different coordinates of a snapped model grid point.
    points = {}
    rows = []
    model_run = None
    for station in stations:
        point = station["lat"], station["lon"]
        if point not in points:
            params = {"lat_lon": f"{point[0]},{point[1]}", "parameters": "tp,2t"}
            for attempt in range(2):
                try:
                    response = client.get(URL, params=params)
                    break
                except httpx.TimeoutException as exc:
                    if attempt == 1:
                        raise ValueError(f"GeoSphere timed out twice for {station['name']}. "
                                         "Please try loading the forecast again later.") from exc
            response.raise_for_status()
            points[point] = _parse(response.json())
        run, hours = points[point]
        if model_run is not None and model_run != run:
            raise ValueError("GeoSphere changed model runs during sync. Please retry.")
        model_run = run
        rows.extend((station["id"], *hour) for hour in hours)
    if not rows:
        raise ValueError("Select a weather station before syncing.")
    return model_run, rows


def sync_forecast(database, river):
    stations = [s for s in database.selected_stations(river) if s["kind"] == "weather"]
    with closing(GeosphereClient()) as client:
        run, rows = fetch_forecast(stations, client)
    database.replace_weather_forecast(river, run, rows)

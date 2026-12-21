"""GeoSphere daily station histories, retaining source values and quality flags."""

from datetime import date, datetime, timedelta
import json
import math
import time

import httpx

from shapely.geometry import Point

from flowmorrow.providers.ehyd import EhydClient, ParsedCSV


DATASET = "klima-v2-1d"
BASE = f"https://dataset.api.hub.geosphere.at/v1/station/historical/{DATASET}"
# Keep automatic and manual snow measurements separate: their coverage differs.
PRODUCTS = {
    "rr": ("precipitation", "mm"),
    "tl_mittel": ("air_temperature", "°C"),
    "tlmin": ("air_temperature_min", "°C"),
    "tlmax": ("air_temperature_max", "°C"),
    "sh": ("snow_depth", "cm"),
    "shneu_manu": ("fresh_snow", "cm"),
}


def parse_history(body, series):
    """Validate all chunks before import; never treat missing readings as zero.

    The envelope retains each original response text and its request URL.
    Daily stamps are provider observation dates, not common UTC-day aggregates.
    """
    envelope = json.loads(body)
    if (envelope.get("dataset") != DATASET
            or envelope.get("station_id") != series["station_id"]
            or series["source_parameter"] not in envelope.get("parameters", [])):
        raise ValueError("Weather archive does not match the requested series")
    observations, flags, source_values = [], {}, {}
    previous = None
    code = series["source_parameter"]
    for chunk in envelope["responses"]:
        data = json.loads(chunk["body"])
        features = data.get("features", [])
        if data.get("type") != "FeatureCollection" or len(features) != 1:
            raise ValueError("Expected exactly one weather station")
        props = features[0]["properties"]
        if str(props["station"]) != series["station_id"].split(":")[-1]:
            raise ValueError("Weather station ID does not match request")
        values = props["parameters"][code]
        if values["unit"] != series["unit"]:
            raise ValueError(f"Unexpected weather unit: {values['unit']!r}")
        quality = props["parameters"][code + "_flag"]["data"]
        stamps = data["timestamps"]
        if not stamps or len(values["data"]) != len(stamps) or len(quality) != len(stamps):
            raise ValueError("Weather timestamps, values and flags have different lengths")
        for stamp, raw, flag in zip(stamps, values["data"], quality):
            day = datetime.fromisoformat(stamp).date()
            if previous is not None and day <= previous:
                raise ValueError("Duplicate or unordered weather dates")
            previous = day
            if raw is not None and (
                isinstance(raw, bool) or not isinstance(raw, (int, float))
                or not math.isfinite(raw)
            ):
                raise ValueError(
                    f"Invalid weather measurement: {raw!r} (type: {type(raw).__name__}) "
                    f"on {day.isoformat()} for {code}; expected a finite number or null"
                )
            if flag is not None and (
                isinstance(flag, bool)
                or not (
                    isinstance(flag, int)
                    or (isinstance(flag, float) and math.isfinite(flag) and flag.is_integer())
                )
            ):
                raise ValueError(
                    f"Invalid weather quality flag: {flag!r} (type: {type(flag).__name__}) "
                    f"on {day.isoformat()} for {code}_flag; "
                    "expected an integer, a finite whole-number float, or null"
                )
            # GeoSphere uses -1 for no precipitation / no snow, not missing.
            value = 0.0 if raw == -1 and code in {"rr", "sh", "sh_manu", "shneu_manu"} else raw
            observations.append((day, value))
            source_values[day] = raw
            # GeoSphere also encodes integer quality codes as JSON floats (20.0).
            # Canonicalize for storage/comparison; the archive retains source JSON.
            flags[day] = str(int(flag)) if flag is not None else None
    if not observations:
        raise ValueError("Weather response contains no observation dates")
    return ParsedCSV(
        {"dataset": DATASET, "source_parameter": code, "station": envelope["station"],
         "parameter": envelope["parameter_metadata"][code], "quality_codes": envelope["quality_codes"],
         "note": "Published daily observation dates; aggregation windows vary by parameter. "
                 "Source -1 (no precipitation/snow) is normalized to zero; source values retained."},
        observations, flags, source_values,
    )


class GeosphereClient(EhydClient):
    def __init__(self):
        super().__init__()
        self._metadata = None
        self._download_cache = {}
        self._download_failure = None
        self._next_request = 0

    def get(self, url, **kwargs):
        for attempt in range(3):
            delay = self._next_request - time.monotonic()
            if delay > 60:
                raise RuntimeError("GeoSphere hourly request limit reached; retry this sync later")
            if delay > 0:
                time.sleep(delay)
            try:
                response = super().get(url, **kwargs)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (429, 502, 503, 504) or attempt == 2:
                    raise
                headers = exc.response.headers
                delay = float(headers.get("retry-after", headers.get("ratelimit-reset", 2 ** attempt)))
                if headers.get("x-ratelimit-remaining-hour") == "0":
                    raise RuntimeError("GeoSphere hourly request limit reached; retry this sync later") from exc
                self._next_request = time.monotonic() + max(1, delay)
            else:
                if response.headers.get("ratelimit-remaining") == "0":
                    self._next_request = time.monotonic() + float(response.headers.get("ratelimit-reset", 1))
                return response

    def metadata(self):
        if self._metadata is None:
            metadata = self.get(BASE + "/metadata").json()
            if not metadata.get("stations") or not metadata.get("parameters"):
                raise ValueError("GeoSphere returned an empty station or parameter catalogue")
            self._metadata = metadata
        return self._metadata

    def discover(self, river="gail", basin=None):
        basin = self.catchment(river) if basin is None else basin
        stations = []
        self.unavailable_station_ids = []
        for s in self.metadata()["stations"]:
            if not s.get("is_active"):
                self.unavailable_station_ids.append(f"geosphere:{s['id']}")
                continue
            if s.get("lon") is None or s.get("lat") is None:
                continue
            if not basin.covers(Point(s["lon"], s["lat"])):
                continue
            # Components of a combined series remain discoverable for spatial
            # provenance, but selection disallows double-counting that history.
            stations.append({
                "id": f"geosphere:{s['id']}", "name": s["name"],
                "watercourse": "", "lon": s["lon"], "lat": s["lat"],
                "closed": not s["is_active"], "kind": "weather",
                "provider": "geosphere", "metadata": s,
            })
        return stations

    def series(self, station_id):
        metadata = self.metadata()
        source_id = station_id.removeprefix("geosphere:")
        station = next((s for s in metadata["stations"] if str(s["id"]) == source_id), None)
        if station is None or not station.get("is_active"):
            raise ValueError("Weather station is closed or no longer in the catalogue")
        parameters = {p["name"]: p for p in metadata["parameters"]}
        result = []
        for code, (parameter, _unit) in PRODUCTS.items():
            if code not in parameters or code + "_flag" not in parameters:
                continue
            result.append({
                "id": f"{station_id}:{DATASET}:{code}", "station_id": station_id,
                "parameter": parameter, "frequency": "daily", "unit": parameters[code]["unit"],
                "url": BASE, "filename": f"{DATASET}-{source_id}-{code}.json",
                "source_parameter": code, "station": station,
                "parameter_metadata": parameters[code],
                "quality_codes": metadata.get("code_lists", {}),
                "start": station["valid_from"][:10],
                "end": min(station["valid_to"][:10], metadata["end_time"][:10],
                           date.today().isoformat()),
            })
        return result

    def download(self, series):
        key = (series["station_id"], series["start"], series["end"])
        if key in self._download_cache:
            return self._download_cache[key]
        if self._download_failure and self._download_failure[0] == key:
            raise RuntimeError(self._download_failure[1])
        try:
            body = self._download_station(series)
        except Exception as exc:
            # One failed batch affects all parameters. Do not redownload all
            # preceding chunks for every remaining series in the same sync.
            self._download_failure = (key, str(exc))
            raise
        # Only retain the current station in memory. All its series share one
        # response archive on disk, rather than duplicating it for every parameter.
        self._download_cache = {key: body}
        self._download_failure = None
        return body

    def _download_station(self, series):
        metadata = self.metadata()
        parameters = {p["name"]: p for p in metadata["parameters"]}
        codes = [code for code in PRODUCTS if code in parameters and code + "_flag" in parameters]
        start, end = date.fromisoformat(series["start"]), date.fromisoformat(series["end"])
        responses = []
        while start <= end:
            # Batch all supported parameters and flags, <= ~41,000 points.
            stop = min(end, date(start.year + 5, 1, 1) - timedelta(days=1))
            response = self.get(BASE, params={
                "station_ids": series["station_id"].split(":")[-1],
                "parameters": ",".join(name for code in codes for name in (code, code + "_flag")),
                "start": f"{start.isoformat()}T00:00",
                "end": f"{stop.isoformat()}T00:00", "output_format": "geojson",
            })
            responses.append({"url": str(response.url), "body": response.text})
            start = stop + timedelta(days=1)
        return json.dumps({
            "dataset": DATASET, "station_id": series["station_id"],
            "parameters": codes, "station": series["station"],
            "parameter_metadata": {code: parameters[code] for code in codes},
            "quality_codes": series["quality_codes"], "responses": responses,
        }, ensure_ascii=False).encode("utf-8")

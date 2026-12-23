"""Historical hourly GeoSphere observations; timestamps are UTC, never local time."""

from datetime import datetime, timedelta, timezone
import math

import pandas as pd

from flowmorrow.providers.geosphere import GeosphereClient


DATASET = "klima-v2-1h"
BASE = f"https://dataset.api.hub.geosphere.at/v1/station/historical/{DATASET}"
PRODUCTS = {"rr": ("precipitation", "mm"), "tl": ("air_temperature", "°C")}
# Include quality flags in the point budget; stay below the API response limit.
POINT_BUDGET = 40000


def utc_timestamp(value):
    """Use the hourly dataset's documented UTC basis when no offset is supplied."""
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def parse_chunk(data, station_id, parameters, start, end):
    """Validate all parameters before publishing any part of a chunk."""
    features = data.get("features")
    timestamps = data.get("timestamps")
    if (data.get("type") != "FeatureCollection" or not isinstance(features, list)
            or not isinstance(timestamps, list)):
        raise ValueError("Expected a weather FeatureCollection with timestamps")
    # A fully empty collection is valid only with an explicitly empty time axis.
    if not features and not timestamps:
        return {}
    if len(features) != 1:
        raise ValueError("Expected exactly one weather station")
    props = features[0]["properties"]
    if str(props["station"]) != station_id.split(":")[-1]:
        raise ValueError("Hourly weather station ID does not match request")
    stamps = [utc_timestamp(value) for value in timestamps]
    previous = None
    for stamp in stamps:
        if (stamp.minute or stamp.second or stamp.microsecond or not start <= stamp <= end
                or (previous is not None and stamp <= previous)):
            raise ValueError("Expected ordered, unique whole-hour timestamps in the request range")
        previous = stamp
    result = {}
    for code, metadata in parameters.items():
        product = props["parameters"][code]
        flags = props["parameters"][code + "_flag"]["data"]
        values = product["data"]
        if not isinstance(values, list) or not isinstance(flags, list):
            raise ValueError("Expected weather value and flag arrays")
        if product["unit"] != metadata["unit"]:
            raise ValueError(f"Unexpected hourly weather unit for {code}")
        if len(values) != len(stamps) or len(flags) != len(stamps):
            raise ValueError("Weather timestamps, values and flags have different lengths")
        rows = []
        for stamp, raw, flag in zip(stamps, values, flags):
            if raw is not None and (
                isinstance(raw, bool) or not isinstance(raw, (int, float))
                or not math.isfinite(raw)
            ):
                raise ValueError(f"Invalid hourly weather value for {code}: {raw!r}")
            if flag is not None and (
                isinstance(flag, bool) or not isinstance(flag, (int, float))
                or not math.isfinite(flag) or int(flag) != flag
            ):
                raise ValueError(f"Invalid hourly weather flag for {code}: {flag!r}")
            # rr=-1 means no precipitation; rr=0 includes trace amounts. A null
            # remains missing. Do not apply precipitation rules to temperature.
            value = 0.0 if code == "rr" and raw == -1 else raw
            rows.append({
                "observed_at": stamp.replace(tzinfo=None), "value": value,
                "original_value": str(raw) if raw is not None else None,
                "quality_flag": str(int(flag)) if flag is not None else None,
            })
        result[code] = pd.DataFrame(
            rows, columns=["observed_at", "value", "original_value", "quality_flag"])
    return result


class HourlyWeatherClient(GeosphereClient):
    def metadata(self):
        if self._metadata is None:
            metadata = self.get(BASE + "/metadata").json()
            if not metadata.get("stations") or not metadata.get("parameters"):
                raise ValueError("GeoSphere returned an empty hourly catalogue")
            self._metadata = metadata
        return self._metadata

    def coverage(self, station_id, start, end):
        """Return the available whole-hour window and supported parameters."""
        metadata = self.metadata()
        station = next((s for s in metadata["stations"]
                        if str(s["id"]) == station_id.split(":")[-1]), None)
        if station is None or not station.get("is_active"):
            raise ValueError("Station has no active hourly history")
        catalogue = {p["name"]: p for p in metadata["parameters"]}
        parameters = {code: catalogue[code] for code in PRODUCTS
                      if code in catalogue and code + "_flag" in catalogue}
        if not parameters:
            raise ValueError("Hourly precipitation and temperature are not offered")
        for code, parameter in parameters.items():
            if parameter["unit"] != PRODUCTS[code][1]:
                raise ValueError(f"Unsupported hourly unit for {code}: {parameter['unit']}")
        start = max(start, utc_timestamp(station["valid_from"]),
                    utc_timestamp(metadata["start_time"]))
        end = min(end, utc_timestamp(station["valid_to"]),
                  utc_timestamp(metadata["end_time"]), datetime.now(timezone.utc))
        # Restrict to complete whole-hour timestamps within the available range.
        if start.minute or start.second or start.microsecond:
            start = start.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        end = end.replace(minute=0, second=0, microsecond=0)
        if start > end:
            raise ValueError("No hourly coverage in the requested UTC date range")
        return start, end, parameters

    def chunks(self, station_id, start, end, codes=None):
        start, end, parameters = self.coverage(station_id, start, end)
        if codes is not None:
            parameters = {code: parameters[code] for code in codes}
        if not parameters:
            raise ValueError("No hourly weather parameters requested")
        metadata = self.metadata()
        station = next(s for s in metadata["stations"]
                       if str(s["id"]) == station_id.split(":")[-1])
        hours = max(1, POINT_BUDGET // (2 * len(parameters)))
        while start <= end:
            stop = min(end, start + timedelta(hours=hours - 1))
            response = self.get(BASE, params={
                "station_ids": station_id.split(":")[-1],
                "parameters": ",".join(name for code in parameters
                                      for name in (code, code + "_flag")),
                "start": start.isoformat(), "end": stop.isoformat(),
                "output_format": "geojson",
            })
            parsed = parse_chunk(response.json(), station_id, parameters, start, stop)
            yield {
                "station_id": station_id, "start": start, "end": stop,
                "url": str(response.url), "body": response.content, "values": parsed,
                "metadata": {"dataset": DATASET, "station": station,
                             "parameters": parameters,
                             "quality_codes": metadata.get("code_lists", {})},
            }
            start = stop + timedelta(hours=1)

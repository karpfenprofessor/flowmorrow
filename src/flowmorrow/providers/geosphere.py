"""GeoSphere station metadata discovery and shared HTTP retry handling."""

import time

import httpx
from shapely.geometry import Point

from flowmorrow.providers.ehyd import EhydClient


BASE = "https://dataset.api.hub.geosphere.at/v1/station/historical/klima-v2-1d"


class GeosphereClient(EhydClient):
    def __init__(self):
        super().__init__()
        self._metadata = None
        self._next_request = 0

    def get(self, url, **kwargs):
        for attempt in range(3):
            delay = self._next_request - time.monotonic()
            if delay > 60:
                raise RuntimeError("GeoSphere request limit reached; retry later")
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
                    raise RuntimeError("GeoSphere request limit reached; retry later") from exc
                self._next_request = time.monotonic() + max(1, delay)
            else:
                if response.headers.get("ratelimit-remaining") == "0":
                    self._next_request = time.monotonic() + float(response.headers.get("ratelimit-reset", 1))
                return response

    def metadata(self):
        if self._metadata is None:
            metadata = self.get(BASE + "/metadata").json()
            if not metadata.get("stations"):
                raise ValueError("GeoSphere returned an empty station catalogue")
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
            stations.append({
                "id": f"geosphere:{s['id']}", "name": s["name"],
                "watercourse": "", "lon": s["lon"], "lat": s["lat"],
                "closed": False, "kind": "weather",
                "provider": "geosphere", "metadata": s,
            })
        return stations

"""Route water and weather stations through one catchment catalogue and worker."""

from flowmorrow.providers.ehyd import EhydClient, SERVICES, parse_csv
from flowmorrow.providers.geosphere import BASE, GeosphereClient, parse_history


class CatchmentClient(EhydClient):
    catalog_version = 3

    def __init__(self):
        super().__init__()
        self.weather = GeosphereClient()
        self.discovery_errors = []
        self.discovered_kinds = []

    def close(self):
        try:
            self.weather.close()
        finally:
            super().close()

    def discover(self, river="gail"):
        basin = self.catchment(river)
        self.discovery_errors = []
        self.discovered_kinds = []
        stations = []
        for kind, discover in (("water", super().discover), ("weather", self.weather.discover)):
            try:
                stations.extend(discover(river, basin=basin))
                self.discovered_kinds.append(kind)
            except Exception as exc:
                self.discovery_errors.append(f"{kind.capitalize()} discovery: {exc}")
        if not self.discovered_kinds:
            raise ValueError("; ".join(self.discovery_errors))
        # A failed provider must not withdraw its previously discovered stations.
        self.unavailable_station_ids = (
            (getattr(self, "unavailable_station_ids", []) if "water" in self.discovered_kinds else [])
            + (getattr(self.weather, "unavailable_station_ids", [])
               if "weather" in self.discovered_kinds else [])
        )
        return stations

    def series(self, station_id):
        if station_id.startswith("geosphere:"):
            return self.weather.series(station_id)
        return super().series(station_id)

    def download(self, series):
        if series["station_id"].startswith("geosphere:"):
            return self.weather.download(series)
        return super().download(series)


def parse_measurements(body, series):
    if series["station_id"].startswith("geosphere:"):
        return parse_history(body, series)
    return parse_csv(body, series["station_id"], series["unit"])


def catalogue_url(station_id):
    if station_id.startswith("geosphere:"):
        return BASE + "/metadata"
    return f"{SERVICES}/Messstellen/info?hzbnr={station_id}"

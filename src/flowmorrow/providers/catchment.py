"""Discover water and weather stations through one catchment catalogue."""

from flowmorrow.providers.ehyd import EhydClient
from flowmorrow.providers.geosphere import GeosphereClient


class CatchmentClient(EhydClient):
    catalog_version = 5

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

"""Configured NGP 2021 total catchments; the registry is the source of truth."""

from dataclasses import dataclass


@dataclass(frozen=True)
class River:
    id: str
    label: str
    basin_id: str
    lon: float
    lat: float
    zoom: int = 8


# Terminal waterbodies, not gauge-upstream catchments. CC BY 4.0,
# BMLUK / Umweltbundesamt. Isel_1 (900540001): 1201.5519816441 km².
RIVERS = {
    "gail": River("gail", "Gail", "901870010", 13.25, 46.64),
    "isel": River("isel", "Isel", "900540001", 12.45, 47.0),
}


def get_river(river_id):
    try:
        return RIVERS[river_id]
    except (KeyError, TypeError):
        raise ValueError(f"Unsupported river: {river_id!r}") from None

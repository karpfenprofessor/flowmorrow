"""Local, atomic snapshots of the official NGP catchments, in WGS84 GeoJSON."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from shapely.geometry import mapping, shape
from shapely.errors import GEOSException

from flowmorrow.rivers import get_river


def load_boundary(directory, river):
    config = get_river(river)
    path = Path(directory) / "catchments" / f"{config.basin_id}.geojson"
    try:
        feature = json.loads(path.read_text(encoding="utf-8"))
        if feature["properties"]["basin_id"] != config.basin_id:
            return None
        geometry = shape(feature["geometry"])
        if geometry.geom_type not in ("Polygon", "MultiPolygon") or geometry.is_empty or not geometry.is_valid:
            return None
        return feature
    except (OSError, ValueError, KeyError, TypeError, GEOSException, AttributeError, IndexError):
        return None


def save_boundary(directory, river, geometry, source):
    config = get_river(river)
    if geometry.geom_type not in ("Polygon", "MultiPolygon") or geometry.is_empty or not geometry.is_valid:
        raise ValueError("Invalid catchment polygon")
    feature = {
        "type": "Feature",
        "properties": {
            "basin_id": config.basin_id, "river": river, "source": source,
            "dataset": "NGP 2021 total catchments",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "attribution": "BMLUK / Umweltbundesamt (CC BY 4.0)",
        },
        "geometry": mapping(geometry),
    }
    folder = Path(directory) / "catchments"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{config.basin_id}.geojson"
    temporary = folder / f"{uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(feature, allow_nan=False), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

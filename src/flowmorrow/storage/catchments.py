"""Local, atomic snapshots of the official NGP catchments, in WGS84 GeoJSON."""

import json
import os
from datetime import datetime, timezone
from uuid import uuid4

from shapely.geometry import mapping, shape
from shapely.errors import GEOSException

from flowmorrow.rivers import get_river
from flowmorrow.storage.catchment_files import checked_path


def load_boundary(directory, river):
    config = get_river(river)
    path = checked_path(directory, "catchments", river, "ngp-2021",
                        f"{config.basin_id}.geojson")
    legacy = checked_path(directory, "catchments", f"{config.basin_id}.geojson")
    if not path.exists() and legacy.is_file():
        feature = _read_boundary(legacy, config.basin_id)
        if feature is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.parent / f"{uuid4().hex}.tmp"
            try:
                temporary.write_bytes(legacy.read_bytes())
                os.replace(temporary, path)
                legacy.unlink()
            finally:
                temporary.unlink(missing_ok=True)
    feature = _read_boundary(path, config.basin_id)
    if feature is not None and legacy.is_file():
        # A previous interrupted migration may have left both copies.
        if _read_boundary(legacy, config.basin_id) is not None:
            legacy.unlink()
    return feature


def _read_boundary(path, basin_id):
    try:
        feature = json.loads(path.read_text(encoding="utf-8"))
        if feature["properties"]["basin_id"] != basin_id:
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
    folder = checked_path(directory, "catchments", river, "ngp-2021")
    folder.mkdir(parents=True, exist_ok=True)
    path = checked_path(directory, "catchments", river, "ngp-2021",
                        f"{config.basin_id}.geojson")
    temporary = folder / f"{uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(feature, allow_nan=False), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

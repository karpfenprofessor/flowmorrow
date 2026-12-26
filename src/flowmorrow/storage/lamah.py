"""River-scoped local LamaH A/B geometry snapshots; no time-series imports."""

import csv
import json
import os
import re
from threading import RLock
from uuid import uuid4

from pyproj import CRS, Transformer
import shapefile
from shapely.geometry import mapping, shape
from shapely.ops import transform

from flowmorrow.rivers import get_river
from flowmorrow.storage.catchment_files import checked_path

_LOCK = RLock()
_GENERATION = re.compile(r"[0-9a-f]{32}")


def _basin_source(basin_type):
    if basin_type not in ("A", "B"):
        raise ValueError("LamaH basin type must be A or B")
    return "full-upstream" if basin_type == "A" else "incremental"


def _folder(directory, river, basin_type="B"):
    get_river(river)
    _basin_source(basin_type)
    return checked_path(directory, "catchments", river, f"lamah-{basin_type.lower()}")


def _generation(folder):
    path = checked_path(folder, "current.json")
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))["generation"]
    if not isinstance(value, str) or not _GENERATION.fullmatch(value):
        raise ValueError("Invalid LamaH generation")
    return value


def load_matches(directory, river, basin_type="B"):
    """Read the active report, including stations with no exact ID match."""
    with _LOCK:
        folder = _folder(directory, river, basin_type)
        generation = _generation(folder)
        if generation is None:
            return []
        path = checked_path(folder, generation, "matches.json")
        return json.loads(path.read_text(encoding="utf-8"))


def load_selected_basins(directory, river, selected, basin_type="B"):
    with _LOCK:
        folder = _folder(directory, river, basin_type)
        generation = _generation(folder)
        if generation is None:
            return None
        features = []
        matches = load_matches(directory, river, basin_type)
        for row in matches:
            if row["station_id"] not in selected or row["basin_id"] is None:
                continue
            station_id = row["station_id"]
            if not isinstance(station_id, str) or not station_id.isdecimal():
                raise ValueError("Invalid saved LamaH station ID")
            path = checked_path(folder, generation, f"{station_id}.geojson")
            feature = json.loads(path.read_text(encoding="utf-8"))
            if (feature["properties"]["station_id"] != station_id
                    or feature["properties"]["river"] != river):
                raise ValueError("Mismatched LamaH geometry")
            features.append(feature)
        return {"type": "FeatureCollection", "basin_type": basin_type, "features": features,
                "hierarchy_max": max((row.get("lamah_order") or 1 for row in matches), default=1)}


def _write(path, value):
    path.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")


def _publish(folder, generation):
    temporary = checked_path(folder, f"{uuid4().hex}.tmp")
    try:
        _write(temporary, {"generation": generation})
        os.replace(temporary, checked_path(folder, "current.json"))
    finally:
        temporary.unlink(missing_ok=True)


def _clean_generation(folder, generation):
    """Remove only recognized generated files, never arbitrary manifest paths."""
    path = checked_path(folder, generation)
    if not path.exists():
        return
    for file in path.iterdir():
        if file.name == "matches.json" or re.fullmatch(r"[0-9]+\.geojson", file.name):
            checked = checked_path(path, file.name)
            if checked.is_file():
                checked.unlink()
    if not any(path.iterdir()):
        path.rmdir()


def _read_topology(source):
    """Read the complete natural drainage network, not cross-basin transfers."""
    topology = {}
    with checked_path(source, "topology", "Gauge_hierarchy.csv").open(
            encoding="utf-8-sig") as file:
        for row in csv.DictReader(file, delimiter=";"):
            gauge = int(row["ID"])
            order = int(row["HIERARCHY"])
            upstream = [int(value) for value in row["NEXTUPID"].split(",")]
            downstream = int(row["NEXTDOWNID"])
            if (gauge <= 0 or order <= 0 or gauge in topology
                    or any(value < 0 for value in upstream) or downstream < 0
                    or (0 in upstream and upstream != [0])):
                raise ValueError(f"Invalid LamaH topology: {gauge}")
            topology[gauge] = {
                "order": order, "upstream": [value for value in upstream if value],
                "downstream": downstream or None,
            }
    for gauge, node in topology.items():
        downstream = node["downstream"]
        if downstream is not None:
            target = topology.get(downstream)
            if (target is None or gauge not in target["upstream"]
                    or target["order"] <= node["order"]):
                raise ValueError(f"Invalid LamaH downstream link: {gauge}")
        for upstream in node["upstream"]:
            if upstream not in topology or topology[upstream]["downstream"] != gauge:
                raise ValueError(f"Invalid LamaH upstream link: {gauge}")
    return topology


def convert_basins(database, river, basin_type="B"):
    """Replace only the requested river/type snapshot after successful staging."""
    get_river(river)
    source_folder = _basin_source(basin_type)
    with _LOCK:
        source = checked_path(database.directory, "lamah-ce")
        gauges = checked_path(source, "gauges", "attributes", "Gauge_attributes.csv")
        by_govnr = {}
        with gauges.open(encoding="utf-8-sig") as file:
            for row in csv.DictReader(file, delimiter=";"):
                if row["country"] == "AUT":
                    by_govnr.setdefault(row["govnr"], set()).add(int(row["ID"]))
        topology = _read_topology(source) if basin_type == "B" else None
        # Resolve source IDs against the entire water catalogue, including other
        # rivers, without inventing stations or skipping missing network nodes.
        internal_ids = {}
        if topology is not None:
            for station in database.query("SELECT id FROM stations WHERE kind='water'"):
                matches = by_govnr.get(station["id"], set())
                if len(matches) == 1:
                    internal_ids.setdefault(next(iter(matches)), []).append(station["id"])
        internal_ids = {gauge: ids[0] for gauge, ids in internal_ids.items() if len(ids) == 1}
        stations = database.query("""
            SELECT rs.river_id, s.id, s.name
            FROM stations s JOIN river_stations rs ON rs.station_id=s.id
            WHERE s.kind='water' AND rs.river_id=? ORDER BY s.id
        """, [river])
        rows = []
        needed = set()
        for station in stations:
            station_id = station["id"]
            if not re.fullmatch(r"[0-9]+", station_id):
                raise ValueError(f"Invalid eHYD station ID: {station_id}")
            matches = by_govnr.get(station_id, set())
            basin_id = next(iter(matches)) if len(matches) == 1 else None
            rows.append({
                "station_id": station_id, "name": station["name"], "basin_id": basin_id,
                "status": "matched" if basin_id is not None else
                          ("ambiguous gauge ID" if matches else "no exact gauge ID match"),
            })
            if basin_id is not None:
                needed.add(basin_id)
            if topology is not None:
                node = topology.get(basin_id)
                if basin_id is not None and node is None:
                    raise ValueError(f"Missing LamaH topology for gauge: {basin_id}")
                rows[-1].update({
                    "lamah_order": node["order"] if node else None,
                    "upstream_station_ids": [
                        internal_ids[value] for value in node["upstream"]
                        if value in internal_ids
                    ] if node else None,
                    "downstream_station_id": internal_ids.get(node["downstream"]) if node else None,
                })
        polygon_folder = checked_path(source, source_folder, "polygons")
        projection = checked_path(polygon_folder, f"Basins_{basin_type}.prj")
        transformer = Transformer.from_crs(
            CRS.from_wkt(projection.read_text()), "EPSG:4326", always_xy=True)
        for suffix in ("shp", "shx", "dbf"):
            checked_path(polygon_folder, f"Basins_{basin_type}.{suffix}")
        geometries = {}
        with shapefile.Reader(str(polygon_folder / f"Basins_{basin_type}.shp")) as reader:
            for record in reader.iterShapeRecords():
                basin_id = int(record.record["ID"])
                if basin_id not in needed:
                    continue
                if basin_id in geometries:
                    raise ValueError(f"Duplicate {basin_type} basin ID: {basin_id}")
                geometry = transform(transformer.transform, shape(record.shape.__geo_interface__))
                if (geometry.geom_type not in ("Polygon", "MultiPolygon")
                        or geometry.is_empty or not geometry.is_valid):
                    raise ValueError(f"Invalid {basin_type} basin geometry: {basin_id}")
                geometries[basin_id] = mapping(geometry)
        missing = needed - geometries.keys()
        if missing:
            raise ValueError(f"Missing {basin_type} polygons for LamaH IDs: {sorted(missing)}")
        generation = uuid4().hex
        folder = _folder(database.directory, river, basin_type)
        previous = _generation(folder)
        stage = checked_path(folder, generation)
        stage.mkdir(parents=True)
        try:
            for row in rows:
                if row["basin_id"] is None:
                    continue
                _write(stage / f"{row['station_id']}.geojson", {
                    "type": "Feature",
                    "properties": {
                        "river": river, "station_id": row["station_id"],
                        "name": row["name"], "basin_id": row["basin_id"],
                        "basin_type": basin_type,
                        "lamah_order": row.get("lamah_order"),
                        "dataset": f"LamaH-CE {basin_type} "
                                   + ("full upstream basins" if basin_type == "A"
                                      else "incremental basins"),
                        "source": f"{source_folder}/polygons/Basins_{basin_type}.shp",
                        "attribution": "LamaH-CE, Klingler et al. (2021), CC BY-SA 4.0",
                    },
                    "geometry": geometries[row["basin_id"]],
                })
            _write(stage / "matches.json", rows)
            # A failed pointer replacement rolls back the station mapping too.
            try:
                with database.transaction() as con:
                    if topology is not None:
                        for row in rows:
                            con.execute("""
                                UPDATE stations SET lamah_id=?, lamah_order=?,
                                    lamah_upstream_station_ids=?, lamah_downstream_station_id=?
                                WHERE id=?
                            """, [row["basin_id"], row["lamah_order"],
                                  json.dumps(row["upstream_station_ids"])
                                  if row["upstream_station_ids"] is not None else None,
                                  row["downstream_station_id"], row["station_id"]])
                    _publish(folder, generation)
            except Exception:
                # If database commit fails after publication, restore the previous
                # pointer while readers are still excluded by the snapshot lock.
                if _generation(folder) == generation:
                    if previous is None:
                        checked_path(folder, "current.json").unlink()
                    else:
                        _publish(folder, previous)
                raise
            if previous is not None:
                _clean_generation(folder, previous)
        finally:
            if _generation(folder) != generation:
                _clean_generation(folder, generation)
        return rows

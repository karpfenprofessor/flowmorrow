"""Official NGP boundary and eHYD station metadata discovery."""

import xml.etree.ElementTree as ET

import httpx
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union
from shapely import make_valid

from flowmorrow.rivers import get_river
from flowmorrow.storage.catchments import load_boundary, save_boundary
from shapely.geometry import shape


STATIONS = (
    "https://gis.lfrz.gv.at/api/geodata/i000501/ogc/features/v1/"
    "collections/i000501:messstellen_owf/items"
)
BASIN_WFS = (
    "https://haleconnect.com/ows/services/"
    "org.709.6684bab2-4804-436c-ac1d-4a86a857d2b2_wfs"
)
GML = "{http://www.opengis.net/gml/3.2}"
def basin_geometry(body: bytes):
    root = ET.fromstring(body)
    polygons = []
    for patch in root.iter(f"{GML}PolygonPatch"):
        def ring(element):
            positions = element.find(f".//{GML}posList")
            numbers = list(map(float, positions.text.split()))
            # INSPIRE EPSG:4326 uses latitude, longitude axis order.
            return [(numbers[i + 1], numbers[i]) for i in range(0, len(numbers), 2)]
        exterior = patch.find(f"{GML}exterior")
        if exterior is not None:
            polygons.append(Polygon(ring(exterior), [
                ring(interior) for interior in patch.findall(f"{GML}interior")
            ]))
    if not polygons:
        raise ValueError("Official catchment geometry is unavailable")
    geometry = make_valid(unary_union([make_valid(p) for p in polygons]))
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError("Invalid catchment geometry")
    return geometry


class EhydClient:
    def __init__(self):
        self.catchment_directory = None
        self.catchment_log = lambda message: None
        self.http = httpx.Client(
            timeout=90, follow_redirects=True,
            headers={"User-Agent": "Flowmorrow/0.1 (local historical data viewer)"},
        )

    def close(self):
        self.http.close()

    def get(self, url, **kwargs):
        response = self.http.get(url, **kwargs)
        response.raise_for_status()
        return response

    def catchment(self, river="gail"):
        config = get_river(river)
        filter_xml = (
            '<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0" '
            'xmlns:hy-p="http://inspire.ec.europa.eu/schemas/hy-p/4.0" '
            'xmlns:hy="http://inspire.ec.europa.eu/schemas/hy/4.0">'
            '<fes:PropertyIsEqualTo><fes:ValueReference>'
            'hy-p:hydroId/hy:HydroIdentifier/hy:localId'
            '</fes:ValueReference><fes:Literal>' + config.basin_id +
            '</fes:Literal></fes:PropertyIsEqualTo></fes:Filter>'
        )
        try:
            geometry = basin_geometry(self.get(BASIN_WFS, params={
                "service": "WFS", "version": "2.0.0", "request": "GetFeature",
                "typeNames": "hy-p:DrainageBasin", "filter": filter_xml,
            }).content)
        except Exception:
            cached = (load_boundary(self.catchment_directory, river)
                      if self.catchment_directory is not None else None)
            if cached is None:
                raise
            self.catchment_log("WFS boundary fetch failed; using the last saved NGP catchment boundary.")
            return shape(cached["geometry"])
        if self.catchment_directory is not None:
            save_boundary(self.catchment_directory, river, geometry, BASIN_WFS)
            self.catchment_log(f"Saved NGP catchment boundary for {config.label} ({config.basin_id}).")
        return geometry

    def discover(self, river="gail", basin=None):
        config = get_river(river)
        basin = self.catchment(river) if basin is None else basin
        stations = []
        self.unavailable_station_ids = []
        offset = 0
        while True:
            page = self.get(STATIONS, params={
                "f": "application/json", "limit": 1000, "startIndex": offset,
            }).json()
            features = page["features"]
            for feature in features:
                coordinates = feature.get("geometry", {}).get("coordinates")
                if not coordinates:
                    continue
                lon, lat = coordinates[:2]
                # Covers (rather than contains) retains stations on the boundary.
                if not basin.covers(Point(lon, lat)):
                    continue
                p = feature["properties"]
                if p.get("aufgelassen") is not None:
                    self.unavailable_station_ids.append(str(p["hzbnr"]))
                    continue
                stations.append({
                    "id": str(p["hzbnr"]), "name": p["name"],
                    "watercourse": p.get("gewaesser", ""),
                    "lon": lon, "lat": lat, "closed": p.get("aufgelassen") is not None,
                    "metadata": p,
                })
            offset += len(features)
            total = page.get("numberMatched")
            if not features or (isinstance(total, (int, float)) and offset >= total):
                break
            if total is None and len(features) < 1000:
                break
        if not stations and not self.unavailable_station_ids:
            raise ValueError(f"Discovery returned no {config.label} stations; existing data preserved")
        return stations

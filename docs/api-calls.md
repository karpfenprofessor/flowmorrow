# Pre-rebuild API reference

This is a reconstruction guide for the external requests made by Flowmorrow at
master commit **`7e2100e2cfe5f658719c1e864bf6602665721616`**, preserved on branch
**`backup/pre-rebuild`**. Recorded on 2026-12-24 by inspecting the implementation,
not by querying live providers. Endpoints and provider behaviour may change.

The branch contains the complete tracked application, tests, and `uv.lock`, plus
this document. It does **not** contain Git-ignored `data/`: DuckDB, downloaded
archives, cached boundaries, LamaH files, and trained models need a separate data
backup. Nothing in this document guarantees that historical provider responses
will remain available.

## 1. Request inventory

All application data requests below use HTTP **GET**, with query parameters
encoded by `httpx`. They require no API key or authentication in this version.

| Purpose | Endpoint | Implementation |
| --- | --- | --- |
| Official NGP total catchment | `https://haleconnect.com/ows/services/org.709.6684bab2-4804-436c-ac1d-4a86a857d2b2_wfs` | [`EhydClient.catchment`](../src/flowmorrow/providers/ehyd.py) |
| eHYD water station catalogue | `https://gis.lfrz.gv.at/api/geodata/i000501/ogc/features/v1/collections/i000501:messstellen_owf/items` | `EhydClient.discover` |
| eHYD station products | `https://ehyd.gv.at/services/Messstellen/info` | `EhydClient.series` |
| eHYD measurement CSV | `https://ehyd.gv.at/services/MessstellenExtraData/owf` | `EhydClient.series`, `download` |
| GeoSphere daily metadata | `https://dataset.api.hub.geosphere.at/v1/station/historical/klima-v2-1d/metadata` | [`GeosphereClient.metadata`](../src/flowmorrow/providers/geosphere.py) |
| GeoSphere daily history | `https://dataset.api.hub.geosphere.at/v1/station/historical/klima-v2-1d` | `GeosphereClient._download_station` |
| GeoSphere hourly metadata | `https://dataset.api.hub.geosphere.at/v1/station/historical/klima-v2-1h/metadata` | [`HourlyWeatherClient.metadata`](../src/flowmorrow/providers/hourly_weather.py) |
| GeoSphere hourly history | `https://dataset.api.hub.geosphere.at/v1/station/historical/klima-v2-1h` | `HourlyWeatherClient.chunks` |
| GeoSphere point forecast | `https://dataset.api.hub.geosphere.at/v1/timeseries/forecast/nwp-v2-1h-1km` | [`fetch_forecast`](../src/flowmorrow/providers/weather_forecast.py) |

### Common HTTP configuration

`EhydClient` creates an `httpx.Client` with `timeout=90`,
`follow_redirects=True`, and this explicit header:

```text
User-Agent: Flowmorrow/0.1 (local historical data viewer)
```

Non-success HTTP responses raise exceptions. There is no automatic eHYD/WFS
retry loop. GeoSphere clients inherit this configuration and add up to three
attempts for HTTP 429, 502, 503, and 504:

- Wait using `retry-after`, else `ratelimit-reset`, else `2 ** attempt` seconds;
  enforce a minimum one-second wait after an error.
- If `x-ratelimit-remaining-hour` is `"0"`, stop rather than wait an hour.
- On success with `ratelimit-remaining: 0`, defer the next request using
  `ratelimit-reset` (default one second).
- A scheduled wait longer than 60 seconds raises an error.
- These are numeric delay headers as interpreted by the current code, not a
  general parser for HTTP-date `Retry-After` values.
- Forecast requests additionally retry a timeout once per point (two attempts).

## 2. UI actions and call order

### Station discovery / Reload Available Stations in Catchment Area

[`SyncManager`](../src/flowmorrow/sync.py) uses
[`CatchmentClient`](../src/flowmorrow/providers/catchment.py):

1. Resolve the selected river's basin ID from [`rivers.py`](../src/flowmorrow/rivers.py).
2. Fetch one official NGP boundary via WFS; save it locally, or use the valid
   saved boundary if the network fetch/parsing fails.
3. Fetch all pages of the eHYD water catalogue; filter station coordinates
   locally against that boundary.
4. Fetch GeoSphere's **daily** metadata catalogue once per client; filter active
   weather stations locally against the same boundary.
5. Save station records and river memberships.
6. For each discovered water station, request its product catalogue separately.
   For each weather station, derive products from the already cached metadata.
7. Save series descriptions, not measurement readings.

Water and weather discovery are attempted independently after obtaining the
boundary. One provider can succeed while the other fails. The worker logs
partial results; it does not fetch another boundary separately for weather.

Automatic discovery is gated by recorded discovery/catalogue version
(`CatchmentClient.catalog_version = 3`). Explicit Reload resets the selected
river's discovered links, selections, and discovery logs **before** network
requests; manual links and saved boundary files survive the reset. This is not
an atomic rollback of the old memberships on failure.

### Daily: Check for New Station Data

For each selected station of the selected river:

1. Refresh its available series via the station product catalogue or GeoSphere
   daily metadata.
2. Download each offered supported series. eHYD returns a full CSV with no date
   range parameter; GeoSphere batches the station's supported weather series.
3. Validate, archive, and merge readings by series/date in DuckDB. Omitted dates
   in later downloads do not erase retained observations.

### Hourly: Import Station Data / Check for new Station Data

- Discharge import is **offline**, from the extracted CSV files and manifest;
  there is no hourly eHYD discharge API request in this implementation.
- Weather sync checks **all available weather stations in the selected catchment**,
  independent of checkboxes, using the hourly catalogue. It requests missing
  hours between 1981-01-01 00:00 UTC and the current UTC hour, clipped to provider
  coverage. Each chunk commits independently. Saved null readings count as
  present; absent timestamps remain eligible for download.
- The catalogue membership initially comes from daily discovery; hourly metadata
  verifies whether those stations offer active hourly history.

### Forecast weather

The forecast action fetches weather at the coordinates of the selected **Daily**
weather stations, one request per distinct coordinate pair. It is separate from
historical weather sync. A successfully validated result replaces that river's
forecast snapshot.

Discovery, Daily sync, and hourly import/weather download share a worker guard.
Network calls are kept outside database transactions.

## 3. NGP WFS boundary

Query parameters:

```text
service=WFS
version=2.0.0
request=GetFeature
typeNames=hy-p:DrainageBasin
filter=<XML below, URL-encoded as a query parameter>
```

```xml
<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0"
            xmlns:hy-p="http://inspire.ec.europa.eu/schemas/hy-p/4.0"
            xmlns:hy="http://inspire.ec.europa.eu/schemas/hy/4.0">
  <fes:PropertyIsEqualTo>
    <fes:ValueReference>hy-p:hydroId/hy:HydroIdentifier/hy:localId</fes:ValueReference>
    <fes:Literal>901870010</fes:Literal>
  </fes:PropertyIsEqualTo>
</fes:Filter>
```

| River | Literal / NGP basin ID |
| --- | --- |
| Gail | `901870010` |
| Isel | `900540001` |

No `srsName`, bounding box, or output format is explicitly sent.
`basin_geometry` parses GML 3.2 `PolygonPatch` exteriors and interiors from the
returned XML. It interprets `posList` pairs as latitude/longitude and swaps them
to longitude/latitude for Shapely; it repairs and unions the polygons.
An empty or invalid result fails.

This is the **total catchment at the end of an NGP waterbody**, not a
gauge-upstream basin, and not a LamaH A/B discovery API.

During app discovery, a validated Polygon/MultiPolygon is atomically saved to
`<data-directory>/catchments/<basin-id>.geojson`, using longitude/latitude
GeoJSON geometry. Properties include `basin_id`, `river`, WFS source URL,
dataset, fetch time, and attribution. A failed fetch/parsing attempt can reuse
the valid cache for that ID; without one, discovery fails. Failed file
replacement keeps the previous file but is reported as an error rather than
silently treated as a successful refresh.

Both Daily and Hourly maps read these files without another API request.
`FLOWMORROW_DATA_DIR` overrides the default `data` directory.
See [`storage/catchments.py`](../src/flowmorrow/storage/catchments.py).

## 4. eHYD station catalogue and CSV downloads

### Catalogue pagination

Parameters for the first page:

```text
f=application/json
limit=1000
startIndex=0
```

Increase `startIndex` by the number of returned `features`, not by a fixed
assumption about page length. Stop at an empty page or when the accumulated count
reaches numeric `numberMatched`; if no total is supplied, stop at a page shorter
than 1000 features.

The response supplies GeoJSON point coordinates `[longitude, latitude]` and
properties such as `hzbnr`, `name`, `gewaesser`, and `aufgelassen`.
Use `basin.covers(Point(lon, lat))` to include boundary points. Ignore entries
without coordinates. Any non-null `aufgelassen` marks a closed station.
HZB station IDs are strings, e.g. Gail/Federaun `212787`.

### Products and file numbers

Request:

```text
GET https://ehyd.gv.at/services/Messstellen/info?hzbnr=212787
```

Recursively search JSON objects/lists for descriptors with `fileName` and
`fileNr`. Only exact `<prefix>-<station-id>.csv` matches are supported:

| Prefix | Parameter | Frequency | Expected unit |
| --- | --- | --- | --- |
| `Q-Tagesmittel` | discharge | daily | m³/s |
| `W-Tagesmittel` | water level | daily | cm |
| `WT-Tagesmittel` | water temperature | daily | °C |
| `WT-Monatsmittel` | water temperature | monthly | °C |

Construct the download using the **returned file number**, converted to integer:

```text
GET https://ehyd.gv.at/services/MessstellenExtraData/owf?id=212787&file=<fileNr>
```

Do not hardcode a file number or assume that product URLs are permanent.
The response must offer a `.csv` attachment in `Content-Disposition`.
No date range or frequency query parameter is sent to this download endpoint.

CSV parsing: UTF-8 with optional BOM, falling back to Windows-1252;
semicolon delimiters, comma decimal separator, metadata before `Werte:`.
Verify `HZB-Nummer` and `Einheit`. Dates use `%d.%m.%Y %H:%M:%S` and become
published observation dates, not converted UTC instants. `Lücke`, `luecke`,
`-9999`, and empty values become missing. Reject malformed, unordered,
duplicate-day, non-finite, or entirely unusable files.

## 5. GeoSphere daily history: klima-v2-1d

Fetch `/metadata` without query parameters. Cache it for the client lifetime,
not permanently. Required top-level fields include nonempty `stations` and
`parameters`; the code also uses `end_time` and optional `code_lists`.

Station metadata uses `id`, `name`, `is_active`, `lon`, `lat`, `valid_from`,
and `valid_to`. Local IDs are `geosphere:<provider-id>`; requests send only the
provider ID. Only active stations inside/on the catchment boundary qualify.
Combined histories and their components can be discovered, but simultaneous
selection of a combined history and its components is rejected to avoid
double-counting.

| Provider code | Meaning | Unit |
| --- | --- | --- |
| `rr` | precipitation | mm |
| `tl_mittel` | mean air temperature | °C |
| `tlmin` | minimum air temperature | °C |
| `tlmax` | maximum air temperature | °C |
| `sh` | snow depth | cm |
| `shneu_manu` | fresh snow, manual | cm |

A product is offered only when both the code and `<code>_flag` exist in the
metadata parameter catalogue. Units come from that catalogue.

Historical GET parameters:

```text
station_ids=<provider-id>
parameters=rr,rr_flag,tl_mittel,tl_mittel_flag,tlmin,tlmin_flag,tlmax,tlmax_flag,sh,sh_flag,shneu_manu,shneu_manu_flag
start=YYYY-MM-DDT00:00
end=YYYY-MM-DDT00:00
output_format=geojson
```

Only supported code/flag pairs are actually included, in the order above.
All supported parameters are downloaded together for one station. Start at
`station.valid_from[:10]`; end at the earliest of `station.valid_to[:10]`,
catalogue `end_time[:10]`, and the local calendar date today. The current daily
implementation does not additionally clip the start to catalogue `start_time`.

For each chunk, the inclusive stop is the earlier of the final date and
December 31 of `start.year + 4`. Continue at `stop + 1 day`.
The daily code thus uses bounded multi-year chunks, not incremental
missing-day requests. Responses are reused for all parameter imports at the
current station; a failed batch is not redownloaded separately for every code.

Expected response: a GeoJSON `FeatureCollection` with exactly one feature,
top-level `timestamps`, and feature properties `station` and `parameters`.
Each parameter has `unit` and `data`; each flag parameter has `data`.
Array lengths must match timestamps; station ID and units must match.
Daily timestamps are interpreted as provider observation dates, not uniform
UTC-day aggregations.

Preserve original readings and flags. In precipitation/snow products, source
`-1` means no precipitation/snow and normalizes to zero; source null stays
missing. Negative temperatures remain temperatures. Quality flags can be
integers or finite integral floats; canonicalize flags to integer strings.
The raw response remains preserved in the archive.

## 6. GeoSphere hourly history: klima-v2-1h

Fetch `/metadata` without parameters once per client. Supported pairs:

```text
rr,rr_flag    precipitation, mm
tl,tl_flag    air temperature, °C
```

Clip the requested interval against station `valid_from`/`valid_to`, catalogue
`start_time`/`end_time`, and current UTC time. Round the start up and end down
to whole hours. Reject inactive stations, unsupported units, or empty coverage.

For each missing interval, call the history endpoint with:

```text
station_ids=<provider-id>
parameters=rr,rr_flag,tl,tl_flag
start=1981-01-01T00:00:00+00:00
end=1981-01-02T00:00:00+00:00
output_format=geojson
```

The dates above illustrate an inclusive UTC interval, not a hardcoded chunk.
Only parameters with missing observations in that interval are requested.
Gaps are detected separately per parameter and identical windows are grouped.
Process windows oldest first. Chunk size is
`40000 // (2 * number_of_requested_parameters)` hours, including both endpoints:
10,000 hours for two parameters, 20,000 for one. Advance one hour beyond the
previous inclusive stop.

Response shape is like the daily FeatureCollection. Validate station, units,
array lengths, ordered unique whole-hour timestamps, and requested bounds.
Missing timezone information is interpreted as UTC. A response with explicitly
empty `features` and `timestamps` is accepted, logged, and left eligible for
retry. Other malformed chunks fail before publication.

For `rr`, source `-1` normalizes to zero, zero includes trace amounts, and null
stays missing. Do not apply this normalization to `tl`. Preserve original values
and quality flags. Existing provider-null hours are present observations and
are not repeatedly downloaded.

## 7. GeoSphere hourly point forecast

No metadata request is made for this dataset. Query parameters:

```text
lat_lon=<latitude>,<longitude>
parameters=tp,2t
```

For example, `lat_lon=46.64,13.25` illustrates the coordinate order; the actual
coordinates come from each selected weather station, not the river map centre.
No explicit start, end, station ID, output format, or model run is requested.
The provider chooses the currently available forecast horizon.

One request per distinct coordinate pair avoids relying on feature order or
matching the requested point to a snapped model-grid coordinate. Reuse the
response for stations sharing identical coordinates.

Expected JSON: `reference_time`, `timestamps`, exactly one feature, and
`features[0].properties.parameters.tp.data` / `2t.data`. The parser uses those
arrays directly, requires timezone-aware timestamps, converts them to UTC,
checks consecutive hourly spacing and matching lengths, and accepts only finite
numeric values or null. It does not derive precipitation increments or convert
units in this provider module. Reject a batch if model `reference_time` changes
between points, rather than mixing forecast runs.

## 8. Browser map requests (separate from Python data APIs)

[`station_map_style`](../src/flowmorrow/app/views.py) configures:

| Resource | URL template | Behaviour |
| --- | --- | --- |
| Raster tiles | `https://a.tile.opentopomap.org/{z}/{x}/{y}.png` | MapLibre requests tiles as needed for viewport/zoom; tile size 256, source max zoom 17. |
| Glyphs | `https://fonts.openmaptiles.org/{fontstack}/{range}.pbf` | Configured glyph template; requested only if the renderer needs glyphs. |

These are browser requests, not calls through `httpx` and not covered by its
headers/retry logic. Attribution links are not additional application data
requests. The catchment overlay is local GeoJSON embedded in the Plotly figure;
turning it on does not query WFS. It defaults off. Background tiles still need
internet even when the catchment is cached.

## 9. Copyable request examples

These Python examples mirror the request shapes without modifying the app's
database. They **make real network calls if you run them**. Choose short,
provider-supported weather ranges; do not loop over the entire history just
to check connectivity.

```python
import httpx

headers = {"User-Agent": "Flowmorrow/0.1 (local historical data viewer)"}
with httpx.Client(timeout=90, follow_redirects=True, headers=headers) as client:
    # Discovery catalogue, first page.
    r = client.get(
        "https://gis.lfrz.gv.at/api/geodata/i000501/ogc/features/v1/"
        "collections/i000501:messstellen_owf/items",
        params={"f": "application/json", "limit": 1000, "startIndex": 0},
    )
    r.raise_for_status()
    stations = r.json()

    # Inspect the actual file descriptors before constructing a CSV request.
    r = client.get(
        "https://ehyd.gv.at/services/Messstellen/info",
        params={"hzbnr": "212787"},
    )
    r.raise_for_status()
    products = r.json()

    # Obtain daily weather station IDs and parameter availability.
    base = "https://dataset.api.hub.geosphere.at/v1/station/historical"
    r = client.get(f"{base}/klima-v2-1d/metadata")
    r.raise_for_status()
    daily_metadata = r.json()
```

For WFS, use the XML from section 3 as the `filter` string:

```python
params = {
    "service": "WFS", "version": "2.0.0", "request": "GetFeature",
    "typeNames": "hy-p:DrainageBasin", "filter": filter_xml,
}
# client.get(WFS_URL_FROM_SECTION_1, params=params)
```

For GeoSphere history, replace `<provider-id>` with an active ID from the
appropriate dataset metadata and choose a range inside that station's coverage:

```python
daily_params = {
    "station_ids": "<provider-id>", "parameters": "rr,rr_flag",
    "start": "2024-01-01T00:00", "end": "2024-01-07T00:00",
    "output_format": "geojson",
}
hourly_params = {
    "station_ids": "<provider-id>", "parameters": "rr,rr_flag,tl,tl_flag",
    "start": "2024-01-01T00:00:00+00:00",
    "end": "2024-01-01T23:00:00+00:00",
    "output_format": "geojson",
}
forecast_params = {"lat_lon": "46.64,13.25", "parameters": "tp,2t"}
```

Use the common HTTP/retry policy above for a production reconstruction; these
minimal examples do not implement retries.

## 10. Persistence and recovery pointers

- Daily raw files live in `<data-directory>/csv/`, with content-addressed names.
  eHYD archives contain CSV bytes. Daily weather archives contain a local JSON
  envelope with original response bodies and request URLs, station/parameter
  metadata, dataset, and quality code lists. Multiple weather series can share
  one archive.
- Daily series and sync records retain source URLs, checksums, and archive paths.
  File publication precedes transactional observation imports.
- Hourly weather values, original values, flags, request URLs, checksums, chunk
  bounds, metadata, and success times are stored in DuckDB. There is **no
  separate raw hourly weather response archive**.
- Forecast values/model run are saved to the selected river's forecast snapshot;
  there is no separate raw forecast archive in this workflow.
- Station data can be shared across rivers; selections and prepared snapshots
  are river-scoped. Deselecting does not delete measurements. Confirmed closed
  or unavailable stations can be purged with their dependent source records.
- LamaH files are local inputs only, not a provider API called by the app.

For schema details see [`database.md`](database.md) and
[`storage/database.py`](../src/flowmorrow/storage/database.py).
For usage and licensing see the original [`README.md`](../README.md).

### Restore the implementation later

Inspect the backup without changing a rebuilt working tree:

```text
git fetch origin
git show origin/backup/pre-rebuild:docs/api-calls.md
git show origin/backup/pre-rebuild:src/flowmorrow/providers/ehyd.py
```

For a complete isolated checkout, with a new destination directory:

```text
git worktree add --detach ../flowmorrow-pre-rebuild origin/backup/pre-rebuild
```

The original source snapshot is the commit at the top of this document; the
backup branch adds documentation only. Install its locked environment with
`uv sync --locked` and run offline regression tests with:

```text
uv run --locked python -m unittest discover -s tests -v
```

Useful focused tests: `test_history.py`, `test_rivers.py`, `test_weather.py`,
`test_hourly_weather.py`, `test_forecast.py`, `test_catchment_cache.py`,
`test_map.py`, and opt-in `test_catchment_map_browser.py`.
Tests contain mocked response examples. Live provider tests remain opt-in:
do not enable `FLOWMORROW_LIVE_TESTS` merely to inspect or restore this backup.

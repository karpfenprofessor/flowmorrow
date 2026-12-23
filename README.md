# Flowmorrow

Flowmorrow is a local Python app for exploring historical river and weather
measurements in Austria's **Gail and Isel catchments**, including their tributaries.
You can discover stations, download their histories, compare measurements and
prepare aligned daily datasets. Short-term discharge forecasting is planned;
model training and live telemetry are not implemented.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run
from the project root:

```powershell
uv sync --locked
uv run --locked flowmorrow app
```

Open <http://127.0.0.1:8050>. Stop with `Ctrl+C`. No API key is required.
Discovery, downloads and map tiles need internet access; charts of stored data
and dataset preparation work offline.

The main menu and the active tab’s submenu stay below the header as you scroll.

## Explore historical measurements

Open **Historical Measurements → Daily** for station
controls and charts. **Hourly** shows the same water and weather station
catalogues and map, with independent saved checkboxes per river. Click **Import
Hourly Data** at the top of Hourly to import local discharge files into DuckDB;
Daily selections and data are never shown in Hourly.
Both station maps show only the station name, ID and status in tooltips.
The **Daily / Hourly** toggle at the right of the **Model** main-menu tab sets
which historical subtab opens when you enter Historical Measurements (and switches
it immediately if already open). You can still choose either historical subtab
manually without changing this default. The toggle starts on Hourly on page load;
it does not change model preparation, training or stored data.

1. Choose **Gail** or **Isel**. On the first visit, Flowmorrow discovers stations
   without downloading measurements.
2. Check water or weather stations in their tables, then click **Check for New
   Station Data**. Use **Sync log** and **Sync history** to follow downloads or
   diagnose failures. If GeoSphere's hourly quota is exhausted, retry later.
3. Choose a measurement and date range. The default chart range ends at the
   latest stored discharge date, or the latest measurement date if no discharge
   is stored.

Daily selections are saved per river and control Daily downloads and charts.
Hourly checkboxes are saved separately per river and do not change Daily
selections or downloads. Unchecking a station keeps its data. **Reload Available
Stations in Catchment Area** resets that river's Daily and Hourly selections and
rebuilds its catalogue. Measurements for active stations are retained; confirmed
closed or unavailable stations and their dependent source records are removed.

### Import hourly discharge

Place the extracted `*-discharge-hourly.csv` files and `station-manifest.csv` in
`data/hourly/extracted/` (under `FLOWMORROW_DATA_DIR` when configured). The manifest
must contain `river`, `ehyd_station_id`, `status`, `filename`, and `discharge_unit`;
only `extracted` entries with an exact active station match in the selected
catchment are imported. Discover the catalogue first if necessary.

Click **Import Station Data** to import all matching files for the current river,
regardless of checkbox selection. **Import log** lists successful, skipped and
failed files. The station measurement columns are then queried from DuckDB.
Hourly weather downloads are separate from this file import. Hourly charts are
not included.

CSV columns are `YYYY;MM;DD;hh;mm;qobs;ckhs;qceq;qcol`, with discharge in m³/s.
Timestamps must be unique whole hours; source wall-clock times are preserved
without assuming a timezone or applying daylight-saving conversions. Empty and
negative discharge codes become missing values; original values and the three
quality fields are retained without quality filtering. Completeness counts
missing hours between the first and last valid readings, inclusive.

Hourly series and timestamped observations have separate tables in the same
database, leaving Daily sync, charts and preparation unchanged. Re-imports update
matching timestamps without duplicating rows or removing omitted readings.
Each file is committed independently; a failed file retains its previous stored
readings and successful-import timestamp. Imports read the extracted files directly
without creating archive copies or modifying the source files. The database retains
the source path alongside the last successful import time.

### Download historical hourly weather

In **Historical → Hourly**, the left panel's **Import Station Data** button imports
local discharge files. In the right panel, click **Check for new Station Data**
to fill missing weather hours for **all available hourly weather stations in the
selected catchment**, regardless of checkbox selection. Each click checks from
**1981-01-01 00:00:00 UTC** through the current UTC hour, even if saved readings
begin later. Checkboxes still control hourly views, not this weather sync.
Discharge data does not set this window and is still imported only from local files.
GeoSphere's `klima-v2-1h` catalogue
is checked for each station; requests are clipped to its available coverage.
The log shows both the requested window and the effective available coverage.
The first supported measurements are precipitation (`rr`, mm) and air temperature
(`tl`, °C), with their quality flags. Stations without matching hourly coverage
are reported in the download log. Hourly selections are independent of Daily
selections; shared stations reuse their stored measurements across rivers.

Downloads run in the background, sharing the Daily sync/discovery guard. The log
reports committed chunks and failures, including quota exhaustion. Retry the
download later to continue after a failure. Precipitation and temperature are checked
independently: saved hours (including provider null values) are skipped, while
missing history, internal gaps and new hours are requested oldest-first in bounded chunks.
Valid empty responses are logged and skipped without blocking later chunks or gaps;
they do not mark hours as filled or create successful chunk records,
so those hours remain eligible for a later retry. Malformed responses and API failures
are still reported as errors.
Hours omitted by the provider remain eligible for retry; this action does not
refresh corrections to already saved hours. Each chunk
is committed atomically for all requested parameters; earlier committed chunks
remain on later failure, and omitted timestamps never erase retained readings.
Both panels provide collapsible logs.

Weather is stored beside discharge in `hourly_series` and `hourly_observations`
in the same DuckDB database. Original values and quality flags are retained
without filtering; nulls remain missing, precipitation `-1` becomes zero, and
precipitation `0` retains its trace-inclusive meaning. Hourly weather sync writes
only to DuckDB, without JSON archives or temporary download files. Chunk records
retain request intervals, source URLs, checksums and successful-import timestamps;
series metadata records the dataset and parameter definitions.
On startup, existing hourly weather archive references are removed and generated
JSON archives and staging files under `data/hourly/weather/raw/` are deleted.
Cleanup is retried on later startups if a file cannot be removed.
Stored readings, local discharge source files and other providers' archives are
preserved; unrelated files and symlinks are not removed.

**Weather timestamps are UTC** (`hourly_series.time_basis='UTC'`). GeoSphere
hourly metadata and observation timestamps without an explicit offset are
interpreted as UTC according to the dataset's time convention; explicit offsets
are converted to UTC. Discharge timestamps remain source wall-clock times with an
unspecified timezone and are not converted. They
must not be joined directly to weather until the discharge time convention is
confirmed. No hourly alignment, preparation or charts are added by this download.

| Provider | Measurements | Interpretation |
| --- | --- | --- |
| eHYD | Daily mean discharge and water level; daily or monthly mean water temperature | Water-level reference datums can change. Check source metadata for long-term comparisons. |
| GeoSphere Austria | Daily precipitation, mean/minimum/maximum air temperature, automatic snow depth and fresh snow | Observation windows vary by parameter and may differ from discharge days. A supported parameter may have gaps or no readings. |

For GeoSphere, select either a combined station history or its component records.
A combined history can span relocations. Original values and quality flags are
retained without automatic quality filtering. The `-1` no-rain/no-snow code
becomes zero; missing values remain gaps. Precipitation `0` means less than
0.1 mm, which can include trace precipitation.

## Prepare and chart daily data

Open **Model → Preparation** and check daily measurements from the current
river's selected stations. Monthly series are excluded. Table filters do not
uncheck hidden inputs; switching rivers clears the input selection.

**Start preparation** aligns inputs from the latest first valid date through the
earliest last valid date, inclusive. Inputs must overlap. Absent days and
non-finite values stay missing; there is no interpolation. A successful run
replaces only this river's saved dataset. A failed run leaves the previous
dataset intact. Source measurements are unchanged.

In the prepared chart, select weather stations for the left axis and water
stations for the right. Filter by date or zoom into the plot; **Reset filter**
restores the full saved range. The snapshot survives restarts and later
source-data revisions until you prepare again.

## Weather forecast

In **Forecast → Weather**, click **Load Weather Forecast** to fetch hourly
precipitation (including snow as water equivalent) and 2 m air temperature for
the current river’s checked weather stations. Each card shows the nearest
[GeoSphere Austria forecast grid point](https://data.hub.geosphere.at/dataset/nwp-v2-1h-1km)
for that station, with local Austrian times and up to 60 hours per model run.
Opening the tab or changing rivers only reads DuckDB. A successful sync replaces
that river’s previous forecast; a failed sync keeps it. The model run and last
successful sync times are shown above the cards.

## Local storage

`data/flowmorrow.duckdb` holds normalized measurements and prepared datasets.
See [the database diagram](docs/database.md) for its tables, columns and
relationships. `data/csv/` holds the latest successful raw snapshots: eHYD CSVs
and GeoSphere JSON envelopes shared by a station's weather series. Syncs add
dates and apply corrections without dropping dates omitted from a later download.
Raw files are not a version archive: each Daily sync removes obsolete generated
files that no current measurement series references, including files left by
removed stations. Unrelated files are left untouched. Failed imports retain the
previous successful raw file; a shared weather file is retained until all its
series have successfully moved to a newer file. Historical sync logs remain in
DuckDB even when their old raw files have been removed.

Set `FLOWMORROW_DATA_DIR` to use another directory. Run **one app process per
data directory** because DuckDB locks the database. Local data is ignored by Git.

## Development and tests

The Python 3.12 package lives in `src/flowmorrow/`: `app/` contains the Dash and
Plotly UI, `providers/` the API clients, and `storage/` the DuckDB layer.
`tests/` contains the `unittest` suite. See [AGENTS.md](AGENTS.md) for the module
map and data contracts.

For a quick smoke run while editing, check the provider parsers, app startup,
resync, river-scoped persistence and preparation rollback:

```powershell
uv run --locked python -m unittest discover -s tests `
  -k CSVTests -k WeatherProviderTests -k test_app_serves_layout `
  -k test_idempotent_resync_corrections_and_latest_archive_only `
  -k test_mixed_sync_is_idempotent_namespaced_and_preserves_quality_and_archives `
  -k test_shared_station_and_independent_persisted_selections `
  -k test_aligns_calendar_keeps_gaps_and_quality_metadata_without_touching_sources `
  -k test_failed_publication_rolls_back_deletions_and_inserts
```

Run the full offline suite before merging:

```powershell
uv run --locked python -m unittest discover -s tests -v
```

After a schema or relationship change, regenerate
[docs/database.md](docs/database.md) and update the app-level relationships in
`storage/schema_diagram.py` if joins changed:

```powershell
uv run --locked python -m flowmorrow.storage.schema_diagram
```

The offline suite fails if the committed diagram is out of date.

Browser tests use Playwright and installed Chrome by default. To use another
installed, supported browser channel, set `FLOWMORROW_BROWSER_CHANNEL`.

```powershell
$env:FLOWMORROW_BROWSER_TESTS = "1"
uv run --locked --extra test python -m unittest discover -s tests -p "*browser.py" -v
Remove-Item Env:FLOWMORROW_BROWSER_TESTS
```

Live provider tests are separate and skipped by default. Only for an explicitly
requested live weather check:

```powershell
$env:FLOWMORROW_LIVE_TESTS = "1"
uv run --locked python -m unittest discover -s tests -p test_weather_live.py -v
Remove-Item Env:FLOWMORROW_LIVE_TESTS
```

## Sources and attribution

- Water measurements and station catalogue: [eHYD / BMLUK](https://ehyd.gv.at/).
- Weather: [GeoSphere Austria Data Hub](https://data.hub.geosphere.at/),
  [daily station histories `klima-v2-1d`](https://data.hub.geosphere.at/dataset/klima-v2-1d), CC BY 4.0.
- Catchments: BMLUK / Umweltbundesamt, CC BY 4.0. [NGP 2021 total catchments](https://geoportal.inspire.gv.at/metadatensuche/inspire/api/records/877186da-a47c-41ab-9739-49c3ae462813):
  Gail `901870010`, Isel `900540001`.
- Map data © OpenStreetMap contributors, SRTM; map style © OpenTopoMap (CC-BY-SA 3.0).

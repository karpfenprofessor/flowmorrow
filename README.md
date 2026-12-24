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
catalogues, with independent saved checkboxes per river. Click **Import
Hourly Data** at the top of Hourly to import local discharge files into DuckDB;
Daily selections and data are never shown in Hourly.
**Catchment Area** starts with the same **Reload Available Stations in Catchment
Area** panel found on Daily, with reload confirmation and the discovery log.
The **Catchment Area Map** follows, showing water and weather stations with
Hourly's saved selection colours; change those selections in either tab's tables.
Below the map, separate **Water Stations** and **Weather Stations** panels show
hourly catalogues with the same columns, checkboxes and stored coverage as Hourly.
Both panels start collapsed; click each heading to expand or collapse it
independently. Checkbox changes save immediately for the selected river and share
Hourly's selections, without changing Daily selections, downloading measurements
or deleting stored data.
The map uses a translucent pink catchment fill with a purple outline. Unselected
water and weather stations are red; selected weather
stations are purple and selected water stations are blue.
The map shows only the station name, ID and status in tooltips. It is available
only in Catchment Area; Daily and Hourly retain their other controls.
**Catchment Area** opens on startup and whenever you enter Historical Measurements.
The **Daily / Hourly** toggle at the right of the **Model** main-menu tab switches
to the corresponding historical subtab when used within Historical Measurements.
You can still choose any historical subtab manually.
The toggle starts on Hourly on page load;
it also selects the frequency used in **Model → Preparation**. Switching it does
not prepare data or change saved snapshots. Training is not yet implemented.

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

Discovery saves the official NGP 2021 catchment boundary as WGS84 GeoJSON in
`data/catchments/<basin-id>.geojson` (under `FLOWMORROW_DATA_DIR` when configured).
Each successful fetch atomically replaces that basin's snapshot. If the WFS fetch
fails, discovery uses the last valid saved boundary and reports this in its log;
without a valid snapshot, boundary discovery fails as before. Reload does not
delete saved boundaries.

The Catchment Area Map has a dropdown in its upper-right corner, without a Plotly toolbar:
**OpenTopoMap** (default) or **OpenTopoMap + API Catchment Area**, which outlines
and lightly shades the saved boundary behind station markers. Before the first
successful boundary fetch, the dropdown indicates that no boundary is saved.
The overlay works from local data; background map tiles still require internet.

### Import hourly discharge

Place the extracted `*-discharge-hourly.csv` files and `station-manifest.csv` in
`data/hourly/extracted/` (under `FLOWMORROW_DATA_DIR` when configured). The manifest
must contain `river`, `ehyd_station_id`, `status`, `filename`, and `discharge_unit`;
only `extracted` entries with an exact active station match in the selected
catchment are imported. Discover the catalogue first if necessary.

Click **Import Station Data** to import all matching files for the current river,
regardless of checkbox selection. **Import log** lists successful, skipped and
failed files. The station measurement columns are then queried from DuckDB.
Hourly weather downloads are separate from this file import. Saved hourly
preparations can be charted under **Model → Preparation**.

CSV columns are `YYYY;MM;DD;hh;mm;qobs;ckhs;qceq;qcol`, with discharge in m³/s.
Timestamps must be unique whole hours. Manifest entries with a positive `lamah_id`
identify original LamaH-CE exports, whose hours are UTC/GMT
([dataset paper, section 4.1](https://essd.copernicus.org/articles/13/4529/2021/#section4)).
Those imports are labelled UTC without shifting hours or applying daylight saving.
Previously imported series are also labelled UTC on startup when their retained
manifest identifies LamaH-CE and its filename matches the stored source path.
Other imports retain an unspecified wall-clock time basis. Empty and
negative discharge codes become missing values; original values and the three
quality fields are retained without quality filtering. Completeness counts
missing hours between the first and last valid readings, inclusive.

Hourly series and timestamped observations have separate tables in the same
database, leaving Daily sync, charts and prepared snapshots unchanged. Re-imports update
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
are converted to UTC. Verified LamaH-CE discharge hours are UTC as well.
Other discharge imports retain unspecified wall-clock times. Preparation rejects
selections with different time bases rather than silently aligning them.

| Provider | Measurements | Interpretation |
| --- | --- | --- |
| eHYD | Daily mean discharge and water level; daily or monthly mean water temperature | Water-level reference datums can change. Check source metadata for long-term comparisons. |
| GeoSphere Austria | Daily precipitation, mean/minimum/maximum air temperature, automatic snow depth and fresh snow | Observation windows vary by parameter and may differ from discharge days. A supported parameter may have gaps or no readings. |

For GeoSphere, select either a combined station history or its component records.
A combined history can span relocations. Original values and quality flags are
retained without automatic quality filtering. The `-1` no-rain/no-snow code
becomes zero; missing values remain gaps. Precipitation `0` means less than
0.1 mm, which can include trace precipitation.

## Drainage configuration

`src/flowmorrow/drainage.py` contains manually curated, catchment-specific
next-downstream gauge links keyed by eHYD/HZB station IDs. Read them with
`get_drainage("gail")`. The Gail main stem is Maria Luggau-Moos → Mauthen →
Rattendorf → Nötsch → Federaun. Thörl on the Gailitz also points to Federaun:
its tributary joins below Nötsch, rather than flowing through that gauge.

A `None` target marks the terminal **configured gauge**, not the physical
catchment outlet. An absent station means unmapped connectivity; Isel is not
mapped yet. Faak-Poglitsch and Presseggen-See are intentionally omitted.
Training uses these links to resolve upstream inputs automatically. They are
not travel times or instructions to sum discharge, and do not change station
selections, preparation or stored measurements.

## Prepare and chart daily or hourly data

Open **Model → Preparation** and choose **Daily / Hourly** with the toggle.
Check measurements from the current river's station selections in the matching
Historical Measurements subtab. Monthly series are excluded. Table filters do not
uncheck hidden inputs; switching rivers or frequency clears the input selection.
The table, coverage preview, progress, saved result and chart follow the toggle.

**Start preparation** aligns inputs from the latest first valid date through the
earliest last valid date or hour, inclusive. Inputs must overlap. Daily gaps and
hourly discharge gaps remain missing.

Hourly weather gaps (including non-finite readings) first use the same
measurement and unit at the same hour from other
selected weather stations: copy one available station, or take an equal-weight
average across available stations. Only original, finite readings are donors;
filled values never propagate. If no donor is available, temperature gaps of
up to **12 consecutive hours** are linearly interpolated between original
observed endpoints. Finally, any remaining missing hourly precipitation is set
to **0**, marked `zero_fallback` (an assumption, not an observed dry hour).
Longer and unbounded temperature gaps remain missing; rainfall is never linearly
interpolated. Prepared rows retain `fill_method` and `donor_station_ids`
alongside the original source values and quality fields. Progress shows
**Validate inputs → Trim & align → Fill gaps → Save preparation**, with donor,
temperature interpolation, precipitation-zero and remaining-missing counts.

A successful run
replaces only this river and frequency's saved dataset: daily and hourly snapshots
coexist. A failed run leaves the previous
dataset intact. Source measurements are unchanged; original values and available
quality fields are retained. A running job keeps its original river and frequency
even if you switch views. Only one preparation runs at a time.

In the prepared chart, select weather stations for the left axis and water
stations for the right. Filter by date or zoom into the plot; **Reset filter**
restores the full saved range. Date filters include every hour of the final day.
Hourly charts initially show the last 31 calendar days and label the saved time
basis, with hours in hover text. The snapshot survives restarts and later
source-data revisions until you prepare again.

## Train an hourly discharge model

Open **Model → Training** with the toggle set to **Hourly**. Choose a prepared
water station and click **Train model**. The dropdown lists gauges with valid
prepared discharge and a drainage mapping. Upstream gauges are resolved
automatically, including indirect upstream gauges and tributaries; there is no
second station picker. Training explains any missing upstream inputs. Isel is
not mapped yet.

First prepare one discharge series in m³/s for the target. In Training, choose
which additional prepared measurements to include: configured upstream discharge
gauges, hourly precipitation (mm), and air temperature (°C). All available
predictors start checked; target discharge is always required. Other inputs are
optional, including training with target discharge alone. Inputs must have a
confirmed UTC time basis. Training reads only the saved preparation, not the
current Historical Measurements station selections. Daily training is not supported.

Each target/input-series selection has its own saved model. Unchecking temperature
and training again retains the model with temperature, so both can be evaluated.
Retraining the same selection replaces only that selection's model on success.
Checkbox order and preparation date do not create a new selection. For a useful
comparison, train both selections from the same prepared snapshot and compare
their held-out errors, not the final-refit replay.

One background job at a time builds features in DuckDB and fits a LightGBM
regressor. It uses 72 hours of recent discharge and weather, observed future
weather, and the lead hour (1–60); calendar date and clock hour are not model
inputs. Historical cutoffs are sampled every seven hours so all clock hours
are represented without expanding every historical hour into 60 rows. Missing
labels and cutoffs without target discharge are omitted. Missing discharge
inputs remain missing. Past temperature interpolation is conservatively
excluded to avoid using observations after the cutoff. Fallback precipitation
zeros are counted separately and excluded from rainfall totals.

The oldest 80% of the prepared time range supplies training examples whose
target times are before the split. Holdout cutoffs start at the split, preventing
target overlap. The result shows mean absolute error (MAE, m³/s), overall and by
lead, compared with carrying the cutoff discharge forward. At least 1,000
training rows and 200 holdout rows are required. If at least three separate
held-out high-flow events exist, the manifest also records a comparison without
upstream inputs. These are exploratory checks with observed future weather, not
weather forecast accuracy or proof of flood forecasting reliability.

After evaluation the model is refitted on all usable rows and saved under
`data/models/<river>/hourly/<station-id>/config-<selection-id>/`
(or `FLOWMORROW_DATA_DIR`).
`current.json` records its model filename, preparation run, input series,
ordered features, settings and evaluation results. Successful publication
atomically replaces that manifest; training or saving failures retain the previous
model. After successful publication, older generated model files for that station
are removed. Cleanup failures are reported in Training without deactivating the
new model; a later successful retrain retries cleanup. Other selections, stations
and unrelated files are untouched. Existing station-level `current.json` models
remain available without migration. The saved model can be reloaded with
`flowmorrow.forecasting.training.load_model(database, river, station_id)`,
which returns the most recently trained LightGBM Booster and its manifest.
Pass an optional `config_id` to load a specific selection; `saved_models` lists
the available manifests and their configuration IDs. Live discharge predictions
from weather forecasts are a subsequent feature.

## Evaluate a saved hourly model

Open **Model → Evaluation** with **Hourly** selected. Choose a station, a saved
input configuration in the **Model** dropdown, and an inclusive date range.
Metrics, lead-hour errors and replay use that selected model's exact inputs.
Replacing preparation keeps saved metrics available, but replay requires retraining
against the new snapshot. Use the arrows beside the date picker to open
the previous or next adjacent 10-day window, bounded by the prepared period.
Changing stations preserves overlapping dates and clears the previous replay.
The aligned chart shows target
discharge (left axis), all prepared temperature inputs (right axis), and
precipitation bars below. Target and model-input upstream discharge traces are
visible by default. Temperatures and available downstream reference gauges start
hidden and can be toggled in the legend; downstream gauges are not model inputs.
All timestamps are UTC, gaps stay missing, and weather traces show prepared values
including fills. Feature construction uses the same fill rules as training.

Click any hourly discharge point to run the saved model at that cutoff, using
72 hours of history and observed future weather for the next 1–60 hours.
The chart overlays predicted **discharge**, a constant-discharge persistence
baseline, a cutoff marker and a shaded history window. Only points with the full
history and future horizon inside the model's prepared period can be replayed.
A changed preparation requires retraining; Evaluation never changes source data,
prepared snapshots or saved models.

**Replay is exploratory, not an independent accuracy test:** the published model
was refitted on all usable rows, and future weather is observed rather than
forecast. A separate error-by-lead chart displays the original chronological
holdout MAE versus persistence, recorded before that refit.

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

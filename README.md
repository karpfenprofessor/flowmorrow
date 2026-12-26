# Flowmorrow

Flowmorrow is a local Python app for exploring stations in Austria's **Gail and
Isel catchments**, working with saved prepared datasets and discharge models,
and loading weather forecasts. Historical measurement downloads and the legacy
hourly file importer have been retired. A local LamaH B importer now supplies
hourly discharge and incremental-basin weather from local files.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run
from the project root:

```powershell
uv sync --locked
uv run --locked flowmorrow app
```

Open <http://127.0.0.1:8050>. Stop with `Ctrl+C`. No API key is required.
Station discovery, weather forecasts and map tiles need internet access.
Saved preparations, models and evaluations work offline.

The main menu and the active tab’s submenu stay below the header as you scroll.

## Explore Catchment Area

**Historical Measurements → Catchment Area** is the only historical subtab and
opens on startup. Choose **Gail** or **Isel** to discover eHYD water stations and
GeoSphere weather stations, including tributaries. Discovery fetches station
metadata and the catchment boundary, **not measurement listings or readings**.
Stations inside or on the catchment boundary are included even when eHYD marks
them closed or GeoSphere marks them inactive (or omits the active flag). These
provider flags remain in station metadata; stations without coordinates are skipped.
The tables' **Official status** and map tooltips show **Closed** for closed water
stations, **Inactive** for inactive weather stations, and **Unknown** when weather
activity is not supplied. These labels do not affect catalogue visibility or selection.

The map is followed by independently collapsible **Water Stations** and
**Weather Stations** tables. Checkboxes save one selection per river for
Catchment Area and weather forecasts, retained for future Model workflows. Existing
Catchment Area/Hourly selections are retained; old Daily flags are removed.
New stations start unchecked. Selection changes do not download or delete data.
Stored hourly coverage columns remain, but are empty after the source cleanup.

**Reload Available Stations in Catchment Area** asks for confirmation, refreshes
station memberships and the boundary, and reports progress in the discovery log.
It preserves matching selections, manual memberships and stored data. Unavailable
stations are hidden rather than purged. If one provider fails, its previous
catalogue and selections remain; retry using Reload.

The **API Catchment Area** overlay uses a translucent pink catchment fill with a
purple outline; the default overlay is **LamaH B Basins (selected stations)**.
Unselected stations are red, selected weather stations purple, and selected water
stations blue. Tooltips show the station name, ID and status.

Discovery saves the official NGP 2021 catchment boundary as WGS84 GeoJSON in
`data/catchments/<river>/ngp-2021/<basin-id>.geojson`
(under `FLOWMORROW_DATA_DIR` when configured).
Existing flat boundary files are migrated locally when read, without re-downloading;
a valid destination is never overwritten by the old copy.
Each successful fetch atomically replaces that basin's snapshot. If the WFS fetch
fails, discovery uses the last valid saved boundary and reports this in its log;
without a valid snapshot, boundary discovery fails as before. Reload does not
delete saved boundaries.

The Catchment Area Map has a dropdown in its upper-right corner, without a Plotly toolbar:
**LamaH B Basins (selected stations)** is the default overlay, over OpenTopoMap.
The map is 550 px tall. Choose **OpenTopoMap** alone or **OpenTopoMap + API Catchment Area**,
which outlines and lightly shades the saved boundary behind station markers. Before the first
successful boundary fetch, the dropdown indicates that no boundary is saved.
The overlay works from local data; background map tiles still require internet.

The **LamaH A and B Catchment Polygons** panel sits beside station reload (stacked
on small screens), with separate **Load LamaH A Basins** and **Load LamaH B Basins**
buttons. They read `data/lamah-ce/gauges/attributes/Gauge_attributes.csv` and,
respectively, `full-upstream/polygons/Basins_A.{shp,shx,dbf,prj}` or
`incremental/polygons/Basins_B.{shp,shx,dbf,prj}` locally. Exact Austrian
`govnr` → LamaH `ID` → polygon `ID` matches are made for all database water
stations belonging to the river selected when clicked, including unchecked stations;
ambiguous or missing
matches are listed rather than guessed. No time series are imported.
The controls use two rows, with A/B buttons on the left and their collapsible
**LamaH A log** and **LamaH B log** on the right (stacked on narrow screens). Logs
contain errors and a matched/unmatched summary, plus the active river's station names, eHYD IDs,
basin IDs and unmatched entries. No standalone load-status labels are shown.

Polygons are reprojected to WGS84 GeoJSON and saved in
`data/catchments/<river>/lamah-a/<generation>/<ehyd-station-id>.geojson` or
`data/catchments/<river>/lamah-b/<generation>/<ehyd-station-id>.geojson`.
A small `current.json` pointer identifies the active generation. Conversion and
staging finish before publishing; the river/type pointer is replaced atomically.
If conversion or publication fails, the previous snapshot stays active.
Reload creates new files and removes the previous generation's generated files,
without deleting unrelated files or following links/junctions. Loading one river
or basin type does not modify the other river's or basin type's files.
The **LamaH A Basins (selected stations)** and **LamaH B Basins (selected stations)**
map options show only checked water stations in the active river. A uses uniform
dark purple; B progresses from darkest violet at order 1 (headwaters) to pale lavender
downstream using the published hierarchy. B uses stronger 60% fills and thin dark
outlines to distinguish basins; A retains its translucent 32% fills.
Colours stay stable when station selections change. Older saved B polygons use
uniform purple until reloaded. Check at least one
matched station to see polygons. API and LamaH overlays are separate menu choices.
A polygons cover the full upstream catchment of each gauge and can overlap.
Loading **LamaH B Basins** also reads `topology/Gauge_hierarchy.csv`, stores the
LamaH gauge ID and hierarchy level in `stations`, and resolves direct upstream/downstream
links to internal station IDs across the water catalogue. Unknown neighbours are
left unresolved, not bypassed; cross-basin transfers are not drainage links.
Discovery refreshes retain these fields. Loading A does not change them.
The water station table shows **LamaH ID** and **Next Downstream Station**,
defaults to ascending LamaH ID (unmatched last), and refreshes
after a successful B load. Stations without a LamaH ID are shaded light red
and their selection checkbox is disabled; any existing saved selection is kept.
The downstream cell shows the immediate next station's
name and its LamaH basin ID when available, or `—` when unresolved.
Unmatched ties use watercourse and station name; manual column sorting remains available.
B polygons are incremental areas between gauges in the complete LamaH network,
not full upstream catchments; matched polygons can leave gaps.
Source: LamaH-CE, Klingler et al. (2021), CC BY-SA 4.0; source files remain unchanged.

### Chart Viewer

Under **Historical Measurements → Chart Viewer**, view the active river's checked
water stations from the Catchment Area table. One figure shows hourly gauge
discharge (m³/s) above the corresponding incremental LamaH B basin precipitation
(mm per hourly interval), with a shared UTC time axis and linked zoom. Matching
colors identify each gauge/basin; clicking a legend entry toggles both traces.
The date picker includes both endpoint dates in UTC and initially shows the last
30 available days. Missing values and absent hours remain gaps, without filling
or aggregation. Missing series are reported above the chart. Only imported data
is used; no map, polygon loading, weather-station selection or network request is
needed. Other imported weather variables are not displayed.

### Import LamaH B measurements

The **LamaH B Measurements** card sits on the left above the map, below the two
discovery/polygon cards. Click **Import LamaH B Measurements** to read local
inputs for the river selected when clicked, including unchecked water stations.
The collapsible **Import log** shows background progress, skipped unmatched
stations, per-gauge row counts, missing-value rows, UTC coverage and errors.
Opening the page or switching rivers does not start an import. The latest run's
log is retained across app restarts.

The importer resolves exact Austrian `govnr` → LamaH `ID` matches from
`data/lamah-ce/gauges/attributes/Gauge_attributes.csv`, then reads:

- `gauges/discharge/hourly/ID_<ID>.csv`: `qobs` in m³/s, preserving `ckhs`,
  `qceq` and `qcol` exactly as supplied.
- `incremental/weather/hourly/ID_<ID>.csv`: all 15 ERA5-Land B basin variables,
  retaining original column names and source units: `2m_temp`, `2m_dp_temp`,
  `10m_wind_u`, `10m_wind_v`, `fcst_alb`, `lai_high_veg`, `lai_low_veg`, `swe`,
  `surf_net_solar_rad`, `surf_net_therm_rad`, `surf_press`, `total_et`, `prec`,
  `volsw_123` and `volsw_4`. These are **basin reanalysis averages**, not readings
  from GeoSphere weather stations or forecasts.

Only hourly B weather and gauge discharge are imported; A weather, static basin
attributes and modeled fluxes are not imported. No downloads or polygon loading
are required by this action. Place the original files in the paths above;
filenames use LamaH IDs, not official gauge numbers. Missing or ambiguous
official-ID matches are logged and skipped. A missing or malformed file for an
exactly matched gauge fails the entire import; no gauges are partially replaced.

UTC `YYYY/MM/DD/hh/mm` fields identify the start of the interval
`[timestamp, timestamp + 1 hour)`. Redundant source `DOY` is not used to derive
dates: it can disagree with the UTC calendar near summer day boundaries.
Duplicate timestamps, invalid dates, non-hourly minutes and invalid numeric
values are rejected. `-999` is stored as NULL, absent hours remain absent, and no
additional interpolation or gap filling is performed. LamaH discharge can
already contain source interpolation; retaining quality fields does not undo it.
See the local `documentation/Info_english/2_Timeseries.txt` and
[the source paper, Appendix A2](https://doi.org/10.5194/essd-13-4529-2021)
for interval, variable-unit and source quality definitions.

DuckDB stores discharge and wide B weather in `lamah_discharge_hourly` and
`lamah_b_weather_hourly`, keyed by LamaH gauge ID and UTC timestamp.
`lamah_gauges` records official-station links. `lamah_import_runs` and
`lamah_import_files` retain run outcomes, source-relative filenames, SHA-256
checksums, row counts and coverage. CSV validation/staging uses a temporary
database, then publication atomically replaces only matched gauges' input rows.
Reruns do not append duplicate hours. Shared gauges have one set of source rows
across rivers. Original CSVs, unrelated gauges, selections, forecasts and existing
prepared snapshots are unchanged. Station tables show imported discharge and
aggregate B weather coverage; a weather row is complete only if all 15 variables
are present. Preparation computes coverage separately for its selected weather
variables; importing does not prepare a dataset or train a model.

## Model workflows

**Model → Preparation** prepares imported LamaH B inputs. **Model → Training**
trains weather-driven and history-only hourly discharge models from that saved
snapshot. **Evaluation** remains a placeholder; its reusable components and
helpers are retained but its callbacks and worker are not mounted.

The manually curated gauge ordering has been removed. Catchment discovery,
geographic boundary filtering, station selections and weather forecasts are
unchanged. Preparation follows stored LamaH links rather than a curated gauge list.

On the next startup, a separate one-time migration removes Flowmorrow-generated
saved model manifests, UUID-named LightGBM artifacts and temporary manifests from
the configured `data/models/<river>/hourly/<numeric-station-id>/` directories and
their `config-<selection-id>` directories. Unrelated files are retained; cleanup
never follows symlinks or junctions or deletion paths from manifests. Failed
deletions are retried without repeating source-measurement cleanup.
Saved prepared snapshots, source measurements added after the earlier cleanup,
station selections, boundaries and forecasts are preserved.

### Prepare and chart hourly LamaH B data

Open **Model → Preparation** after importing LamaH B measurements.

1. **Choose inputs.** Choose a checked Catchment Area gauge with valid imported
   discharge as the target. Its discharge is required; its incremental basin
   precipitation (`prec`), 2 m temperature (`2m_temp`) and snow water equivalent
   (`swe`) start included when available. Immediate upstream discharge starts
   included; farther upstream gauges are offered where known LamaH links connect
   them. Toggle series with one-click checkboxes in the basin/variable matrix;
   upstream weather is independent of discharge. Target discharge is checked and
   locked as required; unavailable series show a dash instead of a checkbox.
   Only checked gauges are offered; known paths can pass through unchecked gauges.
   Missing topology is reported, unknown neighbours are not bypassed, and the
   offered basins need not cover the complete target catchment. Target-only
   preparation works without topology. Disconnected and downstream gauges are
   not offered. Unavailable series cannot be selected.
2. **Review trim and gaps.** The suggested range runs from the latest first valid
   hour to the earliest last valid hour of the selected series, inclusive.
   Coverage uses only the selected variables, not all 15 imported weather columns.
   Optional inclusive UTC date boundaries trim further, clipped to shared valid
    hours. The preview shows the selected range, valid/missing hours, longest
   gaps and complete hours in a compact per-series table.
   Complete hours are not a count of usable training examples; that requires
   lookback and horizon settings in Training.
3. **Save preparation.** One worker validates again, aligns a continuous hourly UTC
   grid and atomically replaces only this river's snapshot on success. A failure
   preserves the old snapshot. No interpolation, weather donors, precipitation
   zero filling, basin averaging, discharge summing or timestamp shifting is
   performed. Absent hours and NULL values remain gaps. Values keep source units:
   discharge in m³/s, precipitation and SWE in mm, and temperature in °C
   (LamaH-CE Appendix A2). The hourly intervals remain `[timestamp, timestamp + 1 hour)`.

The snapshot records the target, selected gauges/variables, source-file paths and
checksums, per-value import run IDs and discharge quality fields. Shared source
measurements, other rivers, selections and original CSVs remain unchanged. A
running job keeps its original river even if you switch views.
Progress reporting stays active outside the Preparation tab and stops after
success or failure, independently of saved-chart refreshes. The Save step is
completed only after the snapshot transaction commits; failed saves retain the
previous snapshot and can be retried.

Saved charts initially show the last 31 calendar days, with separate unit-safe
panels for discharge, precipitation, temperature and SWE and a shared time axis.
Choose saved series and dates or zoom; **Reset filter** restores the full saved
range and resets zoom. Source reimports and changed station selections do not
change the saved snapshot. Older hourly snapshots are labelled **Legacy snapshot**
and their saved values remain readable until replaced by a successful preparation.
Obsolete original-value/fill metadata is removed by the lean-schema migration
below; it is not archived in a compatibility table. The dataset records one
shared time basis, rather than duplicating it per series.

Weather is historical basin reanalysis, not a forecast available at issue time.
Lagged features, chronological splits and model evaluation remain outside Preparation.

### Train hourly discharge models

Open **Model → Training** after saving a LamaH B preparation. The target is locked
to the saved target; change it in Preparation and save again if needed. All saved
optional predictors start checked: upstream discharge (`qobs`), basin precipitation
(`prec`), 2 m temperature (`2m_temp`) and snow water equivalent (`swe`). You may
uncheck any of them, including all predictors for target-discharge-only training.
Gail and Isel use the same workflow without curated drainage mappings. Legacy
snapshots must be replaced with a LamaH B preparation. Training never rereads
source measurements, station selections or current topology.

Click **Check training rows** to count usable cutoff/lead rows and distinct cutoffs
for this selection. These are not counts of independent flood events. Then click
**Train models** to fit:

- **Weather-driven:** recent discharge/weather history plus cumulative precipitation
  from issue time through each lead and temperature at that lead. Historical future
  basin reanalysis stands in for weather forecasts during training.
- **History-only:** the same historical inputs without future weather features,
  fitted and evaluated on exactly the same rows.
- **Persistence** is a comparison, not a fitted model: carry the latest target
  discharge forward.

One background job at a time builds features in DuckDB and fits LightGBM. Progress
and the global activity indicator continue when switching tabs or rivers. Settings
are fixed initially: 72 hours of history, leads 1–60, and cutoffs every seven hours.
There are no calendar date or clock-hour features. LamaH values describe
`[timestamp, timestamp + 1 hour)`; forecast issue times are the end of the last
completed interval. Saved timestamps and source values are not changed. SWE uses
its latest historical value and 24-hour change, never future SWE.

Missing labels and cutoffs without target discharge are omitted. Missing predictors
remain missing for LightGBM; no gap filling or rain zero filling is performed.
Weather rolling summaries require complete windows, otherwise they remain missing.
LamaH discharge quality fields are preserved in the snapshot but do not filter rows.

The oldest 80% of the prepared time range supplies rows whose target times are
strictly before the split; holdout cutoffs start at or after the split, preventing
target overlap. At least 1,000 training rows and 200 holdout rows are required.
Results show MAE (m³/s), overall and by lead, for both models and persistence.
The weather-driven result is labelled **Holdout with historical weather in place
of forecasts**: it is not live forecast accuracy or evidence of flood-warning
reliability. No hyperparameter tuning uses this holdout.

Both models are then refitted on all usable rows and saved under
`data/models/<river>/hourly/<station-id>/config-<selection-id>/`
(or `FLOWMORROW_DATA_DIR`). One atomic `current.json` publication commits the pair,
their ordered features, settings, snapshot run ID, source-file provenance and
holdout metrics. A training or saving failure retains the previous pair.
Successful publication cleans up only older UUID-named artifacts for this selection;
other selections, rivers and unrelated files remain untouched. Cleanup warnings
do not deactivate a successfully published pair.

Changing the input selection creates a separate pair; checkbox order and preparation
date do not create a new configuration. Replacing preparation leaves saved metrics
readable and marks them as belonging to an older snapshot; retrain before reuse.
`flowmorrow.forecasting.training.load_model(database, river, station_id)` returns
the weather-driven Booster and manifest. Pass `history_only=True` for the
history-only Booster with its matching feature columns and metrics, or `config_id`
for a specific input selection. `saved_models` lists saved selections.

**Live prediction is not implemented here.** Before feeding GeoSphere forecasts to
these models, point forecasts must be aligned with the historical incremental-basin
inputs, units and hourly intervals. Historical SWE also needs a timely live source.
Recent discharge/weather history must be available at issue time. Retaining actual
forecast vintages and scoring predictions against them is a separate follow-up;
the current weather sync still replaces its previous run.

### Evaluate a saved hourly model (dormant)

The following describes retained reference components, not an active workflow.
They have not yet been adapted to the new LamaH model pairs.

Open **Model → Evaluation**. Choose a station, a saved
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

`data/flowmorrow.duckdb` holds station catalogues, selections, discovery logs,
prepared datasets and forecasts. See [the database diagram](docs/database.md).
River configuration lives in `src/flowmorrow/rivers.py`, not a duplicate database
table. Official station status comes from provider metadata; catalogue availability
controls eligibility independently of whether a provider labels a station closed
or inactive. Startup removes the retired `stations.closed`, `stations.status`,
`stations.discovered_at`, `hourly_series.source_path` and `hourly_series.metadata`
columns and the unused `rivers` table from existing databases. Stations excluded
by the retired flag remain catalogue-unavailable until successful rediscovery.
Empty legacy `hourly_series` and `hourly_observations` tables are removed on startup
and no longer created on fresh installations. Unexpected nonempty legacy source
tables are retained; the earlier destructive source cleanup is never repeated
on installations where it already ran. Saved snapshots contain independent
copies and do not need those source tables. LamaH imports use the typed tables
described above. Prepared tables
have no frequency column and store one snapshot per river.

### One-time destructive upgrades

The earlier measurement-retirement migration removes the following **once**:

- All Daily/monthly and Hourly source readings and series records, including
  locally imported hourly discharge.
- Historical measurement sync runs/items and hourly weather chunk provenance.
- Daily selection flags, retaining the existing Catchment Area/Hourly selections.
- Recognized generated CSV/JSON archives and staging files under `data/csv/`
  and `data/hourly/weather/raw/`.
- Legacy numeric `*-discharge-hourly.csv` input files and `station-manifest.csv`
  under `data/hourly/extracted/`.

The hourly-only schema migration additionally:

- Deletes all saved Daily prepared datasets, measurements and values, including
  Daily-only rivers. They are not exported.
- Removes `frequency` from the three prepared tables and their primary keys.
- Drops the retired `series`, `observations`, `sync_runs`, `sync_items` and
  `hourly_weather_chunks` tables.

**If you already ran the earlier cleanup, it is not run again.** The new schema
migration preserves hourly source data and does not rescan previously cleaned
file directories. Any pending file deletions from the earlier cleanup still retry.
Both upgrades also support installations that skipped the previous release.

The separate model-retirement migration now removes recognized saved model
artifacts as described under **Model workflows**.

The separate one-time lean-preparation migration drops these obsolete columns:

- `prepared_observations`: `quality_flag`, `source_value`, `original_value`,
  `fill_method`, `donor_station_ids`.
- `prepared_measurements`: `source_first_at`, `source_last_at`, `time_basis`.

**Their contents, including historical fill provenance, are discarded without an
archive.** Back up the database before upgrading if you need that metadata.
Fresh installations do not create these columns, and the older hourly migration
does not recreate them. Removing these fields does not undo fills already
present in an older snapshot; reprepare from LamaH inputs for an unfilled dataset.

**Preserved:** Hourly prepared snapshots (including run IDs, timestamps, saved
values, LamaH discharge quality fields and import/file provenance),
station metadata and discovery logs,
Catchment Area selections, cached boundaries, saved forecasts and unrelated files.
The cleanup does not follow symlinks/junctions or delete files at arbitrary paths
recorded in old database rows. Make a separate backup before upgrading if you
want to retain removed source data or model artifacts; the app does not create
one automatically.

Each schema migration is transactional. The source cleanup commits once. A persistent inventory retries failed file
deletions on later startups without clearing source tables again. Files added
after a completed migration are not subject to this one-time cleanup.

Set `FLOWMORROW_DATA_DIR` to use another directory. Run **one app process per
data directory** because DuckDB locks the database. Local data is ignored by Git.

## Development and tests

The Python 3.12 package lives in `src/flowmorrow/`: `app/` contains the Dash and
Plotly UI, `providers/` the API clients, and `storage/` the DuckDB layer.
`tests/` contains the `unittest` suite. See [AGENTS.md](AGENTS.md) for the module
map and data contracts.

For a quick smoke run, check startup, migration safety, discovery and forecasts:

```powershell
uv run --locked python -m unittest discover -s tests `
  -k AppLayoutTests -k LegacyCleanupTests -k ModelCleanupTests -k HourlySchemaMigrationTests `
  -k DiscoveryTests -k ForecastTests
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

Tests use temporary directories and mocked network responses. Retired historical
measurement live tests were removed; do not make live provider calls unless
explicitly requested.

## Sources and attribution

- Water station catalogue: [eHYD / BMLUK](https://ehyd.gv.at/).
- Weather: [GeoSphere Austria Data Hub](https://data.hub.geosphere.at/),
  [station metadata `klima-v2-1d`](https://data.hub.geosphere.at/dataset/klima-v2-1d), CC BY 4.0.
- Catchments: BMLUK / Umweltbundesamt, CC BY 4.0. [NGP 2021 total catchments](https://geoportal.inspire.gv.at/metadatensuche/inspire/api/records/877186da-a47c-41ab-9739-49c3ae462813):
  Gail `901870010`, Isel `900540001`.
- Map data © OpenStreetMap contributors, SRTM; map style © OpenTopoMap (CC-BY-SA 3.0).

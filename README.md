# Flowmorrow

A lightweight local Python app for exploring historical river measurements from
eHYD and weather measurements from GeoSphere Austria for the **Gail, Isel and their tributaries**. Short-term discharge forecasting
is planned; forecasting and live telemetry are not implemented yet.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run
from the project root:

```powershell
uv sync --locked
uv run --locked flowmorrow app
```

Open <http://127.0.0.1:8050>. Stop with `Ctrl+C`.
`uv` manages Python 3.12, the virtual environment and locked dependencies.

## Use the historical viewer

1. Choose **Gail** or **Isel**. Stations are discovered automatically on the first
   visit; discovery does not download measurements.
2. Select stations in the **Water Stations** and **Weather Stations in the Catchment Area**
   tables (all start unchecked). The weather table is directly below the water table.
3. Click **Check for New Station Data** to download their available history.
4. Choose a measurement and date range to explore the chart. Check **Sync log**
   and **Sync history** for progress and errors.

Water measurements are daily mean discharge, daily mean water level and
daily/monthly mean water temperature. Weather measurements are daily precipitation,
mean/minimum/maximum air temperature, automatic snow depth and fresh snow.
Only these six weather measurements (and their quality flags) are requested.
No API key is required. Weather parameter support does not guarantee readings at
every station; downloaded coverage and completeness are shown separately.

- Station selections persist per river and control both syncing and chart display.
  Unchecking a station keeps its downloaded data.
- Only officially active, catalogue-available stations are stored. Stations confirmed
  closed or unavailable are removed with their dependent database records.
- Both station tables appear on an OpenTopoMap background. Selected water stations
  are larger blue circles; selected weather stations are larger green circles.
  Stations not selected are smaller grey circles, regardless of type.
- Existing installations automatically discover the expanded catalogue once, without
  resetting saved water-station selections. New weather stations start unchecked.
- GeoSphere combined histories and their component records are labelled separately.
  Select either a combined history or its components, not both. Station record counts
  are not unique-location counts, and combined histories can span station relocations.
- Weather histories are downloaded in bounded batches with rate-limit handling.
  All parameters at a station share one raw JSON archive. Full histories can take time;
  an exhausted hourly API quota is reported as an error and can be retried later.
- Syncs add new dates and revise existing values without deleting retained dates.
- **Reload Available Stations in Catchment Area** refreshes the selected river's
  catalogue and resets its selections, preserving measurements for active stations.
- Historical coverage varies and can lag behind the current year. The default chart
  range ends at the latest stored discharge date, not today; if no discharge is stored,
  it falls back to the latest stored measurement date.
- Discovery, downloads and map tiles require internet; saved charts work offline.
- Water-level reference datums can change; consult source metadata for long-term comparisons.
- Weather dates retain the provider's daily observation windows, which vary by parameter
  and do not necessarily align with discharge days. Quality flags and original values
  are retained, with no automatic quality filtering. Whole-number quality flags such
  as `20.0` are stored canonically as `20`; original JSON is preserved in the archive.
  Fractional or non-finite quality flags are rejected. GeoSphere's `-1` no-rain/no-snow
  code is normalized to zero, while missing values remain gaps. Precipitation `0`
  means less than 0.1 mm, not necessarily exactly zero.

## Preparation

Open **Model → Preparation** to select daily measurements from the current river's
checked stations. The filterable table shows measurement type, unit, frequency,
available from–to dates, valid readings, missing days and missing percentage.
Rows start unchecked; monthly series are excluded. Separate **Water measurements**
and **Weather measurements** multi-select dropdowns filter the table by category.
Leave both empty to show all rows, or select categories to show matches from either
dropdown. Filtering does not uncheck rows: hidden checked inputs remain included
in preparation. Column sorting remains available; there is no per-column filter row.
Changing rivers resets the measurement selection.

Select inputs, review the shared date range and click **Start preparation**. The
background workflow shows live step states and an activity log:

1. **Validate** the selection and find the overlap: latest first valid date to
   earliest last valid date, inclusive. Empty or non-overlapping inputs cannot run.
2. **Trim & align** every input to that daily calendar. Absent days and non-finite
   values become null; existing gaps are not filled or interpolated. Quality flags
   and original source values are retained where available.
3. **Save** a snapshot in `prepared_datasets`, `prepared_measurements` and
   `prepared_observations`, each scoped by `river_id`.

The saved result shows dates, measurement/day/row counts and missing values per
measurement. Successful runs atomically replace only the current river's preparation;
failed runs keep the previous dataset. Downloaded source data is never modified.
Saved preparations survive app restarts and later source revisions until rerun.
Progress is in memory; an interrupted run is not resumed after restarting.
Preparation uses local data only, with no tooltips or availability graph.

## Local storage

Data is stored in `data/flowmorrow.duckdb` and `data/csv/` (ignored by Git).
The archive directory holds eHYD CSVs and GeoSphere JSON envelopes containing
original response texts, request URLs and source metadata. Only the latest
successful snapshot referenced by each series is retained.
Weather observation rows include `source_value` and `quality_flag` alongside the
normalized `value`; parameter definitions and quality-code meanings are in series metadata.
Set `FLOWMORROW_DATA_DIR` to use another directory.
Run **only one app process per data directory** because DuckDB locks the database.
Stations shared by both rivers use the same stored measurements.

## Sources

- Measurements and station catalogue: [eHYD / BMLUK](https://ehyd.gv.at/).
- Weather measurements and station catalogue: [GeoSphere Austria Data Hub](https://data.hub.geosphere.at/),
  [daily station histories `klima-v2-1d`](https://data.hub.geosphere.at/dataset/klima-v2-1d),
  CC BY 4.0.
- Catchments: official NGP 2021 total catchments, including tributaries:
  Gail `901870010`, Isel `900540001`.
  [Catchment service and metadata](https://geoportal.inspire.gv.at/metadatensuche/inspire/api/records/877186da-a47c-41ab-9739-49c3ae462813).
- Attribution: eHYD / BMLUK; catchments BMLUK / Umweltbundesamt, CC BY 4.0;
  map data © OpenStreetMap contributors, SRTM; map style © OpenTopoMap (CC-BY-SA 3.0).

## Tests

Run the offline test suite:

```powershell
uv run --locked python -m unittest discover -s tests -v
```

Browser and live API integration tests are opt-in and skipped by default.
The bounded weather live integration test checks discovery for both catchments,
recent samples of all six supported parameters, archival/storage and historical precipitation,
using temporary storage only:

```powershell
$env:FLOWMORROW_LIVE_TESTS = "1"
uv run --locked python -m unittest discover -s tests -p test_weather_live.py -v
Remove-Item Env:FLOWMORROW_LIVE_TESTS
```

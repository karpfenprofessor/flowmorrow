# Flowmorrow

A lightweight local Python app for short-term river discharge forecasts.
The Dash UI imports and explores historical eHYD measurements for the Gail and
its tributaries. Forecasting and live telemetry are not part of this phase.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first.
From the project root:

```powershell
uv sync --locked
uv run --locked flowmorrow app
```

Open <http://127.0.0.1:8050>. Stop the server with `Ctrl+C`.

`uv` manages the local `.venv` and installs Python 3.12 if needed. The committed
`uv.lock` records dependency versions for reproducible installations.
The module command `uv run --locked python -m flowmorrow.app` also remains available.

## Historical viewer

The first tab, **Historical Measurements**, contains the station table, map,
chart, and measurement sync history. The river dropdown starts at **Gail**.

On the first browser visit with an empty catalogue, station discovery runs
automatically. It queries the entire Austrian Gail catchment polygon and eHYD
station catalogue, including tributaries, closed gauges and lake gauges.
Discovery checks offered measurement products but **does not download observations**.
Later visits immediately use the saved catalogue without automatic network requests.
Use **Refresh stations** beside the river dropdown to refresh metadata and
availability explicitly; saved selections are preserved and new stations are unchecked.
A failed first discovery is not automatically retried on every visit; use Refresh.
Stations missing from the refreshed catalogue stay visible as unavailable.

Every station initially starts **unchecked for syncing**. Check the desired
stations in the table and click **Apply selection** to save those choices.
Selections persist across restarts. Then click **Sync measurements** to download
the full history for selected, catalogue-available stations only. Measurement
sync does not rediscover the catchment or add stations.

Daily mean discharge, daily mean water level, and available daily/monthly mean
water temperature are imported. File numbers are discovered from eHYD's
catalogue, not hardcoded. No API key is required.

All discovered stations appear on the map, including closed stations and lake
gauges without discharge. Clicking markers toggles the same multi-selection used
by the chart's station dropdown. Choose a measurement and inclusive date range.
Chart selection is independent of sync selection and initially empty.
The range spans **365 days ending at the
latest stored non-missing discharge date**, not today. Before the first import
the range is empty. The **Latest 365 days** button restores this range.

Discovery and sync run in a background thread. You can continue viewing existing data.
Overlapping discovery, sync and destructive actions are prevented. Progress, the last 20
run summaries, and the latest run's per-station/series results are displayed.
All run and item history remains in the database until **Clear data** is used.

### Excluding stations and clearing data

- **Apply selection** asks for confirmation before deselecting previously selected
  stations or removing stored data. Confirming deletes their observations and
  downloaded CSVs, while keeping station metadata and previous sync-history entries.
  Cancelling leaves saved selections and data unchanged. Checkbox edits alone do
  not change stored selections or remove data.
- Excluded stations appear **red** on the map. This is separate from the official
  closure flag displayed in the table. Closed stations can be selected manually;
  there is no hardcoded cutoff at Federaun.
- **Clear data** confirms before deleting all observations, generated CSVs and
  measurement sync history. Station metadata, available product descriptors,
  discovery history, and saved sync selections are retained. The next sync can
  repopulate selected stations.
- Existing databases are migrated without dropping station metadata. Legacy
  stations start unchecked; any legacy measurements are retained until applying
  a selection (with deletion confirmation) or clearing data.

## Local storage and updates

Default location: `data/flowmorrow.duckdb` and `data/csv/` (ignored by Git).
Set `FLOWMORROW_DATA_DIR` to use another directory. Run only one app process per
data directory; DuckDB owns its process-level file lock.

Tables: `stations`, `series`, `observations`, `sync_runs`, `sync_items`,
`discovery_runs`. Station sync choices are persisted in `stations.sync_enabled`.
Observations are keyed by series and published interval-start date. Each fully
validated CSV replaces that series' complete snapshot transactionally, including
explicit gaps and withdrawn dates. Repeated syncs do not duplicate observations.
Only the latest successfully imported CSV per series is retained, together with
its checksum and source metadata. Failed downloads/parsing preserve prior data.
Each station/series failure is recorded without stopping other stations.

CSV parsing handles CP1252/UTF-8, metadata preambles, semicolons, decimal commas,
and `Lücke` markers. Units and station identity are validated. Published dates
are not guessed to be UTC timestamps. Monthly temperature is labelled monthly;
missing dates remain gaps rather than interpolated chart values.

Historical water levels may involve changing gauge datums; consult the original
CSV metadata before comparing levels across long periods.

## Sources and coverage

- Stations: [eHYD OGC surface-water catalogue](https://gis.lfrz.gv.at/api/geodata/i000501/ogc/features/v1/collections/i000501:messstellen_owf).
- Downloads: `https://ehyd.gv.at/services/Messstellen/info?hzbnr=…`, then the
  explicitly offered `MessstellenExtraData/owf` CSV attachment.
- Catchment: official **NGP 2021 total catchment `901870010`**, terminal Gail
  waterbody. This includes nested tributaries and the lower catchment beyond
  Federaun, not merely the area upstream of that gauge. Station coordinates are
  spatially matched to this polygon; names are not used to infer membership.
  [Catchment metadata and service](https://geoportal.inspire.gv.at/metadatensuche/inspire/api/records/877186da-a47c-41ab-9739-49c3ae462813).
- Attribution: eHYD / BMLUK; catchment BMLUK / Umweltbundesamt, CC BY 4.0.
  Map tiles: © OpenStreetMap contributors.

The map includes stations **published in the eHYD historical catalogue**. It is
not the larger set of provisional gauges offered by provincial live services.
Public validated histories lag behind the current year, and coverage varies by
station. The current import does not request live telemetry, precipitation,
sediment, or monthly discharge extremes. Startup and chart access work without
the network; syncing and the map basemap require internet access.

## Tests

```powershell
uv run --locked python -m unittest discover -s tests -v
```

Opt-in browser test (installed Chrome by default, or set
`FLOWMORROW_BROWSER_CHANNEL=msedge`):

```powershell
uv sync --extra test
$env:FLOWMORROW_BROWSER_TESTS = "1"
uv run --locked --extra test python -m unittest discover -s tests -p test_browser.py -v
```

Opt-in live integration test downloads the complete catchment into an isolated
temporary database, never the application's data directory:

```powershell
$env:FLOWMORROW_LIVE_TESTS = "1"
uv run --locked python -m unittest discover -s tests -p test_live.py -v
```

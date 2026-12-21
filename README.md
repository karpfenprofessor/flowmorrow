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
Use **Reload Available Stations in Catchment Area** at the top of the tab to
start fresh. After confirmation, it deletes the selected river's observations,
generated CSVs, catalogue, selections, and previous sync/discovery logs, then
queries available stations again. All stations start unchecked. If discovery
fails, old data stays deleted and the new failure is logged; use Reload to retry.
Only Gail is currently supported; unsupported rivers are rejected before deletion.
The **Discovery log** beneath the reload button is hidden when empty and collapsed
on page load. Click its header to open it, or confirm a reload to open it
automatically. It updates with station queries, per-station measurement checks,
errors and the final result. The log remains available afterward and is reset
on the next reload.

Every station initially starts **unchecked for syncing**. Check the desired
stations in **Stations in the Catchment area**; choices save automatically.
Selections persist across restarts. Then click **Check for New Station Data** to download
the full history for selected, catalogue-available stations only. Measurement
sync does not rediscover the catchment or add stations.

Daily mean discharge, daily mean water level, and available daily/monthly mean
water temperature are imported. File numbers are discovered from eHYD's
catalogue, not hardcoded. No API key is required.

All discovered stations appear on the map, including closed stations and lake
gauges without discharge. Green markers indicate selected stations; red markers
indicate excluded stations, independently of sync success or official closure.
Markers are informational and do not change selection. The table checkboxes
control both syncing and chart display; there is no separate chart selector.
Choose a measurement and inclusive date range.
The range spans **365 days ending at the
latest stored non-missing discharge date**, not today. Before the first import
the range is empty. The **Latest 365 days** button restores this range.

Discovery and sync run in a background thread. You can continue viewing existing data.
Overlapping discovery, sync and destructive actions are prevented. The **Sync log**
shows current progress. **Sync history** is collapsed by default, with the latest
result visible in its header. Expand it to see the last 20 runs, then expand a run
for station/measurement results, UTC timing, parsed/new/revised row counts and
errors. Optional technical details include source URLs, archive filenames and
checksums; older archive files may no longer exist. Catalogue checks are listed
separately from downloads, and unavailable values appear as “—”. Polling preserves
expanded/collapsed state; page reload starts collapsed again.
Run and item history remains until **Clear data** or catchment reload is used.

### Excluding stations and clearing data

- Checking or unchecking a station immediately saves the choice and updates the
  map and chart. Unchecking excludes it from future syncing but retains stored
  observations, CSVs and history. Rechecking displays stored data without a download.
  Selection controls are unavailable while discovery or syncing is running.
- Excluded stations appear **red** on the map. This is separate from the official
  closure flag displayed in the table. Closed stations can be selected manually;
  there is no hardcoded cutoff at Federaun.
- **Clear data** confirms before deleting all observations, generated CSVs and
  measurement sync history. Station metadata, available product descriptors,
  discovery history, and saved sync selections are retained. The next sync can
  repopulate selected stations.
- Existing databases are migrated without dropping station metadata. Legacy
  stations start unchecked; legacy measurements remain until clearing or reloading.

## Local storage and updates

Default location: `data/flowmorrow.duckdb` and `data/csv/` (ignored by Git).
Set `FLOWMORROW_DATA_DIR` to use another directory. Run only one app process per
data directory; DuckDB owns its process-level file lock.

Tables: `stations`, `series`, `observations`, `sync_runs`, `sync_items`,
`discovery_runs`, `discovery_events`. Station sync choices are persisted in
`stations.sync_enabled`.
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

For an isolated **Sync history** UI review with offline mock data (successful,
partial, failed and interrupted runs), run:

```powershell
uv run --locked python tests/preview_sync_history.py
```

Open <http://127.0.0.1:8051>. This uses a temporary database, not your saved data.
The history browser regression can be run with `FLOWMORROW_BROWSER_TESTS=1` and
`-p test_sync_history_browser.py` using the browser test command above.

Opt-in live integration test downloads the complete catchment into an isolated
temporary database, never the application's data directory:

```powershell
$env:FLOWMORROW_LIVE_TESTS = "1"
uv run --locked python -m unittest discover -s tests -p test_live.py -v
```

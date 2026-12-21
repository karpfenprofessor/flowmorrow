# Flowmorrow

A lightweight local Python app for short-term river discharge forecasts.
The Dash UI imports and explores historical eHYD measurements for the Gail,
Isel and their tributaries. Forecasting and live telemetry are not part of this phase.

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
chart, and measurement sync history. Choose **Gail** or **Isel** in the river
dropdown (Gail is the default). Switching rivers preserves saved data and
restores that river's selections, logs, map and default date range.

On the first visit to each river with an empty catalogue, station discovery runs
automatically. It queries that river's official total-catchment polygon and eHYD
station catalogue, including tributaries, closed gauges and lake gauges.
Discovery checks offered measurement products but **does not download observations**.
Later visits immediately use the saved catalogue without automatic network requests.
Use **Reload Available Stations in Catchment Area** at the top of the tab to
rebuild the selected river's discovered station memberships. After confirmation,
its memberships, selections and discovery logs are reset, then stations are
queried again. All stations start unchecked. Shared station records, measurements,
CSVs, sync history and any manual memberships are retained. If discovery fails,
measurements remain stored but discovered memberships stay empty; use Reload to
retry. Other rivers are unaffected. Unsupported rivers are rejected before changes.
The **Discovery log** beneath the reload button is hidden when empty and collapsed
on page load. Click its header to open it, or confirm a reload to open it
automatically. It updates with station queries, per-station measurement checks,
errors and the final result. The log remains available afterward and is reset
on the next reload.

Every station initially starts **unchecked for syncing**. Check the desired
stations in **Stations in the Catchment area**; choices save automatically.
Selections are per river and persist across restarts. Then click **Check for New Station Data** to download
the full history for selected, catalogue-available stations only. Measurement
sync does not rediscover the catchment or add stations.

Daily mean discharge, daily mean water level, and available daily/monthly mean
water temperature are imported. File numbers are discovered from eHYD's
catalogue, not hardcoded. No API key is required.

The station table's **Downloaded measurements** column shows the earliest and
latest stored non-missing dates for each measurement series, with daily and monthly
series listed separately. These ranges may contain gaps. Series without stored
values show **Not downloaded**; retained data remains visible regardless of current
catalogue availability. **Last successful sync** is the download time, not an
observation date.

**Measurement completeness** shows expected values, missing values and the missing
percentage for each series within that same date range (inclusive). Expected values
are calendar days for daily series or calendar months for monthly series. Missing
values include both stored nulls and absent dates; dates outside the displayed
range are not counted. Series without non-missing values show **Not downloaded**.

All discovered stations appear on the map, including closed stations and lake
gauges without discharge. Green markers indicate selected stations; red markers
indicate excluded stations, independently of sync success or official closure.
Markers are informational and do not change selection. The table checkboxes
control both syncing and chart display; there is no separate chart selector.
Choose a measurement and inclusive date range.
The range spans **365 days ending at the
latest stored non-missing discharge date**, not today. Before the first import
the range is empty. Switching rivers resets the range for the selected catchment.

Discovery and sync run in a background thread. You can continue viewing existing data.
Overlapping discovery, sync and destructive actions are prevented. The **Sync log**
shows current progress. **Sync history** is collapsed by default, with the latest
result visible in its header. Expand it to see the last 20 runs, then expand a run
for station/measurement results, UTC timing, parsed/new/revised row counts and
errors. Optional technical details include source URLs, archive filenames and
checksums; older archive files may no longer exist. Catalogue checks are listed
separately from downloads, and unavailable values appear as “—”. Polling preserves
expanded/collapsed state; page reload starts collapsed again.
Run and item history is retained; the UI displays the latest 20 runs per river.

### Excluding stations and retaining data

- Checking or unchecking a station immediately saves the choice and updates the
  map and chart. Unchecking excludes it from future syncing but retains stored
  observations, CSVs and history. Rechecking displays stored data without a download.
  Selection controls are unavailable while discovery or syncing is running.
- Excluded stations appear **red** on the map. This is separate from the official
  closure flag displayed in the table. Closed stations can be selected manually;
  there is no hardcoded cutoff at Federaun.
- Loaded station measurements are never cleared by the app. Later syncs add new
  dates and correct existing values while retaining dates absent from the source.
  Syncing a shared station through either river updates the same stored data.
- Existing Gail databases are migrated automatically, preserving station
  metadata, saved checkbox selections, measurements, CSVs and logs. Very old
  databases without saved selections start unchecked.

## Local storage and updates

Default location: `data/flowmorrow.duckdb` and `data/csv/` (ignored by Git).
Set `FLOWMORROW_DATA_DIR` to use another directory. Run only one app process per
data directory; DuckDB owns its process-level file lock.

Tables: `rivers`, `river_stations`, `stations`, `series`, `observations`,
`sync_runs`, `sync_items`, `discovery_runs`, `discovery_events`.
Stations are unique by eHYD ID. `river_stations` is a many-to-many membership
table with per-river `sync_enabled` choices and separate `discovered` / `manual`
flags (manual editing has no UI yet). Series, observations and CSVs are shared:
downloading a station through one river makes its data available in every river
that links it. Sync/discovery runs record their initiating `river_id`.
Discovery updates only the selected river's memberships; it never withdraws
another river's stations. Unlinked station data is retained, not automatically
garbage-collected.

The static registry in `src/flowmorrow/rivers.py` defines river IDs, labels,
official total-catchment IDs and default map views. It is synchronized into
`rivers` on startup. Add a verified registry entry to support another river
from the same providers; no API credentials are required.
Observations are keyed by series and published interval-start date. Each fully
validated CSV is merged transactionally: new dates are added, existing dates are
updated (including explicit missing-value corrections), and dates absent from the
download are retained. Repeated syncs do not duplicate observations.
Only the latest successfully imported CSV per series is retained, together with
its checksum and source metadata. Retained observations can therefore extend
beyond the latest CSV's coverage. Failed downloads/parsing preserve prior data.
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
- Gail: official **NGP 2021 total catchment `901870010`**, terminal Gail
  waterbody. This includes nested tributaries and the lower catchment beyond
  Federaun, not merely the area upstream of that gauge. Station coordinates are
  spatially matched to the catchment polygon; names are not used to infer membership.
  [Catchment metadata and service](https://geoportal.inspire.gv.at/metadatensuche/inspire/api/records/877186da-a47c-41ab-9739-49c3ae462813).
- Isel: official **NGP 2021 total catchment `900540001`** (`Isel_1`), terminal
  reach at Lienz before the Drau confluence, including its nested tributaries.
  Verified against the [WISA NGP 2021 waterbody search](https://maps.wisa.bmluk.gv.at/gewaesserbewirtschaftungsplan-2021)
  and the same official catchment WFS on 2026-12-21; published area
  **1,201.5519816441 km²**, bounds 12.121174–12.783371° E,
  46.816906–47.157911° N. This is not just the catchment upstream of an Isel gauge.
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

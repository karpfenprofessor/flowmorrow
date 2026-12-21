# Flowmorrow

A lightweight local Python app for exploring historical river measurements from
eHYD for the **Gail, Isel and their tributaries**. Short-term discharge forecasting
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
2. Select stations in **Stations in the Catchment area** (all start unchecked).
3. Click **Check for New Station Data** to download their available history.
4. Choose a measurement and date range to explore the chart. Check **Sync log**
   and **Sync history** for progress and errors.

Available measurements are daily mean discharge, daily mean water level and
daily/monthly mean water temperature. No API key is required.

- Station selections persist per river and control both syncing and chart display.
  Unchecking a station keeps its downloaded data.
- Syncs add new dates and revise existing values without deleting retained dates.
- **Reload Available Stations in Catchment Area** refreshes the selected river's
  catalogue and resets its selections, but preserves downloaded measurements.
- Historical coverage varies and can lag behind the current year. The default chart
  range ends at the latest stored discharge date, not today.
- Discovery, downloads and map tiles require internet; saved charts work offline.
- Water-level reference datums can change; consult source metadata for long-term comparisons.

## Local storage

Data is stored in `data/flowmorrow.duckdb` and `data/csv/` (ignored by Git).
Set `FLOWMORROW_DATA_DIR` to use another directory.
Run **only one app process per data directory** because DuckDB locks the database.
Stations shared by both rivers use the same stored measurements.

## Sources

- Measurements and station catalogue: [eHYD / BMLUK](https://ehyd.gv.at/).
- Catchments: official NGP 2021 total catchments, including tributaries:
  Gail `901870010`, Isel `900540001`.
  [Catchment service and metadata](https://geoportal.inspire.gv.at/metadatensuche/inspire/api/records/877186da-a47c-41ab-9739-49c3ae462813).
- Attribution: eHYD / BMLUK; catchments BMLUK / Umweltbundesamt, CC BY 4.0;
  map tiles © OpenStreetMap contributors.

## Tests

Run the offline test suite:

```powershell
uv run --locked python -m unittest discover -s tests -v
```

Browser and live API integration tests are opt-in and skipped by default.

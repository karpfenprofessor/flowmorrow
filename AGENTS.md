# Working on Flowmorrow

Flowmorrow is a local Python 3.12 app for exploring Gail and Isel station
catalogues, saved prepared datasets and discharge models, and weather forecasts.
Historical measurement downloads and the legacy importer are retired; the local
LamaH B importer stores discharge and basin weather separately from prepared data.
See [README.md](README.md) for setup, user workflows,
provider semantics and test commands.

## Where to make changes

Paths below are relative to `src/flowmorrow/`.

| Area | Responsibility |
| --- | --- |
| `cli.py`, `app/` | Start the Dash app; render Plotly charts, layouts and callbacks. Reuse styles in `app/assets/`. |
| `rivers.py` | River identifiers and catchment configuration. |
| `providers/` | Station catalogue and boundary discovery (`ehyd.py`, `geosphere.py`), plus weather forecasts. |
| `sync.py` | Coordinate station-only background discovery and progress. |
| `lamah_import.py`, `storage/lamah_measurements.py`, `app/lamah_import.py` | Background local LamaH B import, typed source tables, validation and action card. |
| `storage/database.py`, `storage/legacy_cleanup.py`, `storage/hourly_migration.py`, `storage/model_cleanup.py` | DuckDB schema, migrations, scoped cleanup, queries and hourly prepared snapshots. |
| `storage/schema_diagram.py` | Generate [docs/database.md](docs/database.md) and declare its app-level table relationships. |
| `preparation.py` | Validate overlapping dates and manage background preparation. `app/preparation.py` is its UI. |
| `forecasting/`, `app/training.py` | Saved LamaH B snapshot training, paired weather-driven/history-only models and chronological metrics. Evaluation replay remains dormant; keep its reusable UI components. |

Use the existing stack (uv, Dash, Plotly, DuckDB, pandas, httpx and Shapely).
Follow the nearest existing workflow before adding a dependency or abstraction.
Keep parsing and persistence out of UI callbacks. Limit changes to the task;
update the README when commands or user-visible behavior change.

## Data contracts to preserve

- **River scope:** Stations shared by two rivers share measurements, but station
  selections and prepared datasets belong to one river. Deselecting a station
  must not delete its measurements or archives.
- **Discovery:** Fetch station metadata and boundaries only, not measurement
  listings or readings. Reconcile only successful provider scopes. Reload retains
  matching selections and manual links; unavailable stations are hidden, not
  purged. Keep network calls outside database transactions.
- **Legacy cleanup:** The one-time startup migration removes all legacy Daily
  and Hourly source readings and known archive/import files, but preserves
  hourly prepared snapshots, models, forecasts, discovery data and Catchment selections.
  Never traverse links or junctions, trust arbitrary stored file paths as deletion
  targets, or repeat source-table deletion when retrying failed file cleanup.
- **Hourly schema:** Drop retired Daily source/sync tables and Daily snapshots;
  prepared tables have no frequency column. Keep hourly run IDs, values and
  LamaH quality/import provenance intact. The separate lean-preparation migration
  removes obsolete original-value/fill metadata and per-series source coverage/time basis
  without an archive; do not recreate those fields. Never
  repeat the earlier source cleanup on installations that already ran it.
- **Model retirement:** The separate one-time model cleanup removes only recognized
  app-generated artifacts within configured model directories. Preserve prepared
  snapshots, selections, discovery, forecasts and unrelated files; never traverse
  links/junctions or use manifest paths as deletion targets. No hand-curated
  production gauge ordering remains.
- **Preparation:** Align hourly inputs over their inclusive common valid range.
  Preserve discharge and weather gaps, LamaH quality fields and import provenance;
  no gap filling is performed. Replace only the selected river's snapshot on success; a
  failed preparation must keep the previous snapshot and source measurements.
- **Schema changes:** Support existing DuckDB installations as well as fresh
  databases. Check the migration path before changing tables or defaults.
  Regenerate `docs/database.md` with
  `uv run --locked python -m flowmorrow.storage.schema_diagram`, and update the
  sections or app-level relationships in `storage/schema_diagram.py` when
  tables or joins change. The offline suite checks that the diagram is current.

## Verification

- Run relevant offline `unittest` cases with `uv run --locked`; the full suite
  is `uv run --locked python -m unittest discover -s tests -v`.
- Use temporary data directories and mocked provider responses. For a bug fix,
  add regression coverage if existing tests don't exercise the failure.
- Browser tests are opt-in. Use them for interactions that callback tests cannot
  verify, such as Plotly zoom or switching rivers in the rendered app.
- **Do not enable `FLOWMORROW_LIVE_TESTS` or run live API integration tests
  unless the user explicitly requests a live check.**

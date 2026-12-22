# Working on Flowmorrow

Flowmorrow is a local Python 3.12 app for exploring historical measurements and
preparing daily datasets for the Gail and Isel catchments. Short-term discharge
forecasting is planned. See [README.md](README.md) for setup, user workflows,
provider semantics and test commands.

## Where to make changes

Paths below are relative to `src/flowmorrow/`.

| Area | Responsibility |
| --- | --- |
| `cli.py`, `app/` | Start the Dash app; render Plotly charts, layouts and callbacks. Reuse styles in `app/assets/`. |
| `rivers.py` | River identifiers and catchment configuration. |
| `providers/` | Fetch and parse provider data (`ehyd.py`, `geosphere.py`); `catchment.py` routes requests. |
| `sync.py` | Coordinate discovery, downloads, raw archive replacement and sync progress. |
| `storage/database.py` | DuckDB schema, migrations, queries, transactional imports and prepared snapshots. |
| `storage/schema_diagram.py` | Generate [docs/database.md](docs/database.md) and declare its app-level table relationships. |
| `preparation.py` | Validate overlapping dates and manage background preparation. `app/preparation.py` is its UI. |
| `forecasting/` | Reserved for future forecasting work. |

Use the existing stack (uv, Dash, Plotly, DuckDB, pandas, httpx and Shapely).
Follow the nearest existing workflow before adding a dependency or abstraction.
Keep parsing and persistence out of UI callbacks. Limit changes to the task;
update the README when commands or user-visible behavior change.

## Data contracts to preserve

- **River scope:** Stations shared by two rivers share measurements, but station
  selections and prepared datasets belong to one river. Deselecting a station
  must not delete its measurements or archives.
- **Sync:** Merge additions and corrections by series and date. A date absent
  from a later download must not erase a retained reading. Keep network calls
  outside database transactions.
- **Archives:** Commit a reference only after the new raw file is in place.
  Keep the previous successful snapshot on import failure; multiple weather
  series can reference the same archive.
- **Weather:** Preserve the original value and quality flag alongside the
  normalized value. Missing, trace precipitation and provider sentinel codes
  have different meanings; follow the provider parser.
- **Preparation:** Align daily inputs over their inclusive common valid range.
  Preserve gaps. Replace only the selected river's snapshot on success; a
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

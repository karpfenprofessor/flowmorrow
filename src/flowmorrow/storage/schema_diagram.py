"""Generate the app-level DuckDB schema diagram in docs/database.md."""

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from flowmorrow.storage.database import Database


ROOT = Path(__file__).resolve().parents[3]
DIAGRAM_PATH = ROOT / "docs" / "database.md"
GENERATE_COMMAND = "uv run --locked python -m flowmorrow.storage.schema_diagram"

# Mermaid ER attribute types cannot contain spaces.
MERMAID_TYPES = {
    "TIMESTAMP WITH TIME ZONE": "TIMESTAMPTZ",
    "TIME WITH TIME ZONE": "TIMETZ",
    "DOUBLE PRECISION": "DOUBLE",
}


@dataclass(frozen=True)
class Section:
    title: str
    description: str
    tables: tuple[str, ...]


@dataclass(frozen=True)
class Relationship:
    parent_table: str
    parent_columns: tuple[str, ...]
    child_table: str
    child_columns: tuple[str, ...]
    optional: bool = False


SECTIONS = (
    Section(
        "Rivers and measurements",
        "Catalogue, river membership and one station selection per river. River configuration "
        "is defined in rivers.py, not duplicated in the database. The existing "
        "hourly_station_selections table stores Catchment Area selections for Model and Forecast. "
          "Empty legacy hourly source tables, Daily sources and retired measurement sync tables "
          "are removed; unexpected nonempty legacy source tables are preserved on upgrades. "
          "Loading LamaH B basins stores "
         "the source gauge ID and hierarchy on stations. Direct drainage links use internal "
         "station IDs: upstream IDs are a JSON list, downstream is nullable. Unknown neighbours "
         "are not replaced with more distant gauges; the complete source topology stays in local files.",
         ("river_stations", "hourly_station_selections", "stations"),
    ),
    Section(
        "LamaH B source measurements",
        "Local LamaH-CE discharge and wide ERA5-Land incremental B basin weather, shared "
        "across rivers by source gauge ID. Mapping uses exact Austrian official gauge IDs. "
        "UTC timestamps index the start of each hourly interval. Values retain source units "
        "and discharge quality fields; -999 becomes NULL without gap filling. Import files "
        "record SHA-256, coverage and missing-row counts (weather counts rows with any missing "
        "variable). Successful imports atomically replace matched gauges only, not prepared "
        "snapshots or selections. Import runs and file inventories retain provenance of "
        "previous imports; source CSVs remain unchanged.",
        ("stations", "lamah_import_runs", "lamah_gauges", "lamah_import_files",
         "lamah_discharge_hourly", "lamah_b_weather_hourly"),
    ),
    Section(
        "Station discovery",
        "Station-only discovery runs and their progress logs, scoped by river.",
        ("discovery_runs", "discovery_events"),
    ),
    Section(
        "Application migrations",
        "One-time startup migrations and pending legacy file deletions. Database cleanup commits "
        "once; failed file deletions are retried without clearing measurements again. "
        "Model artifact retirement has its own one-time inventory.",
        ("app_migrations", "legacy_cleanup_files", "model_cleanup_files"),
    ),
    Section(
        "Prepared data and forecasts",
         "One published hourly snapshot per river, with a target gauge, selected discharge and "
         "incremental B basin precipitation, temperature and SWE on a continuous UTC grid. "
         "No gap filling or timestamp shifting. Snapshot station/series metadata and source-file "
         "checksums are retained copies, not links to the live catalogue. Values retain import "
          "run provenance and discharge quality fields. A one-time migration removes retired "
          "original-value/fill metadata and per-series source coverage/time-basis columns without "
          "archiving them. Existing snapshot values and run IDs remain intact. One shared time "
          "basis is stored on the dataset. Forecasts are river-scoped.",
         ("lamah_import_runs", "prepared_datasets", "prepared_measurements", "prepared_observations",
         "weather_forecast_runs", "weather_forecast_hours"),
    ),
)

# DuckDB does not declare foreign keys, so application-maintained relationships
# are listed explicitly. Parent columns must match the parent's primary key.
RELATIONSHIPS = (
    Relationship("stations", ("id",), "lamah_gauges", ("station_id",)),
    Relationship("lamah_import_runs", ("id",), "lamah_import_files", ("run_id",)),
    Relationship("lamah_import_runs", ("id",), "lamah_discharge_hourly", ("import_run_id",)),
    Relationship("lamah_import_runs", ("id",), "lamah_b_weather_hourly", ("import_run_id",)),
    Relationship("lamah_gauges", ("gauge_id",), "lamah_import_files", ("gauge_id",)),
    Relationship("lamah_gauges", ("gauge_id",), "lamah_discharge_hourly", ("gauge_id",)),
    Relationship("lamah_gauges", ("gauge_id",), "lamah_b_weather_hourly", ("gauge_id",)),
    Relationship("stations", ("id",), "river_stations", ("station_id",)),
    Relationship("stations", ("id",), "hourly_station_selections", ("station_id",)),
    Relationship("stations", ("id",), "stations", ("lamah_downstream_station_id",), optional=True),
    Relationship("discovery_runs", ("id",), "discovery_events", ("run_id",)),
    Relationship("prepared_datasets", ("river_id",), "prepared_measurements", ("river_id",)),
    Relationship("prepared_measurements", ("river_id", "series_id"),
                   "prepared_observations", ("river_id", "series_id")),
    Relationship("lamah_import_runs", ("id",),
                 "prepared_observations", ("import_run_id",), optional=True),
    Relationship("weather_forecast_runs", ("river_id",),
                 "weather_forecast_hours", ("river_id",)),
)


def mermaid_type(column_type):
    return MERMAID_TYPES.get(column_type, column_type.replace(" ", "_"))


def read_schema(connection):
    """Return ordered columns and primary-key columns for every main table."""
    primary_keys = {
        table: tuple(columns)
        for table, columns in connection.execute("""
            SELECT table_name, constraint_column_names
            FROM duckdb_constraints()
            WHERE schema_name = 'main' AND constraint_type = 'PRIMARY KEY'
        """).fetchall()
    }
    rows = connection.execute("""
        SELECT c.table_name, c.column_name, c.data_type
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_catalog = c.table_catalog
         AND t.table_schema = c.table_schema
         AND t.table_name = c.table_name
        WHERE c.table_schema = 'main' AND t.table_type = 'BASE TABLE'
        ORDER BY c.table_name, c.ordinal_position
    """).fetchall()
    schema = {}
    for table, name, column_type in rows:
        columns = schema.setdefault(table, [])
        columns.append({
            "name": name,
            "type": mermaid_type(column_type),
            "primary_key": name in primary_keys.get(table, ()),
        })
    return schema


def current_schema():
    """Initialize an empty database in a temporary directory and read its schema."""
    with TemporaryDirectory() as directory:
        database = Database(directory)
        try:
            return read_schema(database.connection)
        finally:
            database.close()


def validate_mapping(schema):
    mapped = {
        table: tuple(column["name"] for column in columns)
        for table, columns in schema.items()
    }
    assigned = {table for section in SECTIONS for table in section.tables}
    unassigned = sorted(set(schema) - assigned)
    if unassigned:
        raise ValueError(
            "Schema tables not assigned to a diagram section: "
            + ", ".join(unassigned)
            + ". Add them to SECTIONS and RELATIONSHIPS."
        )
    for section in SECTIONS:
        if len(section.tables) != len(set(section.tables)):
            raise ValueError(f"Duplicate table in diagram section {section.title!r}")
        missing = [table for table in section.tables if table not in schema]
        if missing:
            raise ValueError(
                f"Diagram section {section.title!r} references missing tables: "
                + ", ".join(missing)
            )
    for relation in RELATIONSHIPS:
        name = (f"{relation.parent_table}({', '.join(relation.parent_columns)}) -> "
                f"{relation.child_table}({', '.join(relation.child_columns)})")
        for table, columns in (
            (relation.parent_table, relation.parent_columns),
            (relation.child_table, relation.child_columns),
        ):
            if table not in mapped:
                raise ValueError(f"Relationship {name} references missing table {table!r}")
            unknown = [column for column in columns if column not in mapped[table]]
            if unknown:
                raise ValueError(
                    f"Relationship {name} references missing columns on {table!r}: "
                    + ", ".join(unknown)
                )
        primary_key = tuple(
            column["name"] for column in schema[relation.parent_table]
            if column["primary_key"]
        )
        if relation.parent_columns != primary_key:
            raise ValueError(
                f"Relationship {name} must reference the primary key of "
                f"{relation.parent_table!r}: {', '.join(primary_key)}"
            )
        if len(relation.parent_columns) != len(relation.child_columns):
            raise ValueError(f"Relationship {name} has mismatched composite columns")
        if not any(
            relation.parent_table in section.tables
            and relation.child_table in section.tables
            for section in SECTIONS
        ):
            raise ValueError(f"Relationship {name} does not appear in any diagram section")


def render_entity(table, columns):
    lines = [f"    {table} {{"]
    for column in columns:
        key = " PK" if column["primary_key"] else ""
        lines.append(f"        {column['type']} {column['name']}{key}")
    lines.append("    }")
    return lines


def render_relationship(relation):
    label = ", ".join(relation.child_columns)
    if relation.optional:
        label += " (optional)"
    return (
        f"    {relation.parent_table} ||--o{{ {relation.child_table} "
        f': "{label}"'
    )


def render_diagram(schema):
    validate_mapping(schema)
    lines = [
        "# Database diagram",
        "",
        f"<!-- Generated by `{GENERATE_COMMAND}`; do not edit by hand. -->",
        "",
        "DuckDB does not declare foreign keys. Lines show the relationships",
        "maintained by Flowmorrow; primary keys are marked `PK`. Shared tables",
        "repeat between sections so each diagram can be read on its own.",
    ]
    for section in SECTIONS:
        included = set(section.tables)
        lines.extend(["", f"## {section.title}", "", section.description, "", "```mermaid", "erDiagram"])
        for table in section.tables:
            lines.extend(render_entity(table, schema[table]))
        for relation in RELATIONSHIPS:
            if relation.parent_table in included and relation.child_table in included:
                lines.append(render_relationship(relation))
        lines.append("```")
    return "\n".join(lines) + "\n"


def write_diagram(path=DIAGRAM_PATH):
    markdown = render_diagram(current_schema())
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8", newline="\n")
    return path


def main():
    path = write_diagram()
    print(f"Wrote {path.relative_to(ROOT).as_posix()}")


if __name__ == "__main__":
    main()

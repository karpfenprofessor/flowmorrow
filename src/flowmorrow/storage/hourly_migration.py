"""Hourly-only prepared schema and the upgrade from frequency-scoped snapshots."""

PREPARED_SCHEMA = """
    CREATE TABLE IF NOT EXISTS prepared_datasets (
        river_id VARCHAR PRIMARY KEY, run_id VARCHAR, created_at VARCHAR,
        first_at TIMESTAMP, last_at TIMESTAMP, measurement_count INTEGER,
        step_count BIGINT, row_count BIGINT, missing_count BIGINT, time_basis VARCHAR
    );
    CREATE TABLE IF NOT EXISTS prepared_measurements (
        river_id VARCHAR, series_id VARCHAR, station_id VARCHAR, station_name VARCHAR,
        parameter VARCHAR, unit VARCHAR, kind VARCHAR,
        valid_count BIGINT, missing_count BIGINT,
        PRIMARY KEY (river_id, series_id)
    );
    CREATE TABLE IF NOT EXISTS prepared_observations (
        river_id VARCHAR, series_id VARCHAR, observed_at TIMESTAMP, value DOUBLE,
        ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR,
        PRIMARY KEY (river_id, series_id, observed_at)
    );
"""
PREPARED_TABLES = ("prepared_datasets", "prepared_measurements", "prepared_observations")
RETIRED_TABLES = ("observations", "series", "sync_items", "sync_runs", "hourly_weather_chunks")
MIGRATION = "hourly_only_preparation_v1"
LEAN_MIGRATION = "lean_preparation_columns_v1"
RETIRED_PREPARED_COLUMNS = {
    "prepared_measurements": ("source_first_at", "source_last_at", "time_basis"),
    "prepared_observations": (
        "quality_flag", "source_value", "original_value", "fill_method", "donor_station_ids",
    ),
}


def migrate_hourly_preparation(database):
    """Keep hourly values/run IDs verbatim; discard Daily snapshots atomically."""
    with database.transaction() as con:
        if con.execute("SELECT 1 FROM app_migrations WHERE id=? AND completed", [MIGRATION]).fetchone():
            return
        columns = {row[1] for row in con.execute("PRAGMA table_info('prepared_datasets')").fetchall()}
        if "frequency" in columns or "first_day" in columns:
            for table in PREPARED_TABLES:
                con.execute(f"ALTER TABLE {table} RENAME TO {table}_pre_hourly")
            con.execute(PREPARED_SCHEMA)
            # Date-only snapshots predate hourly preparation and are all Daily.
            if "frequency" in columns:
                for table in PREPARED_TABLES:
                    old_columns = {row[1] for row in con.execute(
                        f"PRAGMA table_info('{table}_pre_hourly')").fetchall()}
                    kept = [row[1] for row in con.execute(f"PRAGMA table_info('{table}')").fetchall()
                            if row[1] in old_columns]
                    names = ", ".join(kept)
                    con.execute(f"""
                        INSERT INTO {table} ({names})
                        SELECT {names} FROM {table}_pre_hourly WHERE frequency='hourly'
                    """)
            for table in reversed(PREPARED_TABLES):
                con.execute(f"DROP TABLE {table}_pre_hourly")
        for table in RETIRED_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {table}")
        con.execute("INSERT INTO app_migrations VALUES (?, true) "
                     "ON CONFLICT(id) DO UPDATE SET completed=true", [MIGRATION])


def prune_prepared_columns(database):
    """Drop retired metadata once, without rewriting snapshot values or source data."""
    with database.transaction() as con:
        if con.execute("SELECT 1 FROM app_migrations WHERE id=? AND completed",
                       [LEAN_MIGRATION]).fetchone():
            return
        for table, columns in RETIRED_PREPARED_COLUMNS.items():
            for column in columns:
                con.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
        con.execute("INSERT INTO app_migrations VALUES (?, true) "
                    "ON CONFLICT(id) DO UPDATE SET completed=true", [LEAN_MIGRATION])

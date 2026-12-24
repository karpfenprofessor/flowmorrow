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
        source_first_at TIMESTAMP, source_last_at TIMESTAMP,
        valid_count BIGINT, missing_count BIGINT, time_basis VARCHAR,
        PRIMARY KEY (river_id, series_id)
    );
    CREATE TABLE IF NOT EXISTS prepared_observations (
        river_id VARCHAR, series_id VARCHAR, observed_at TIMESTAMP, value DOUBLE,
        quality_flag VARCHAR, source_value DOUBLE, original_value VARCHAR,
        ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR, fill_method VARCHAR,
        donor_station_ids VARCHAR[],
        PRIMARY KEY (river_id, series_id, observed_at)
    );
"""
PREPARED_TABLES = ("prepared_datasets", "prepared_measurements", "prepared_observations")
RETIRED_TABLES = ("observations", "series", "sync_items", "sync_runs", "hourly_weather_chunks")
MIGRATION = "hourly_only_preparation_v1"
PROVENANCE_SCHEMA = """
    ALTER TABLE prepared_observations ADD COLUMN IF NOT EXISTS fill_method VARCHAR;
    ALTER TABLE prepared_observations ADD COLUMN IF NOT EXISTS donor_station_ids VARCHAR[];
"""


def migrate_hourly_preparation(database):
    """Keep hourly values/run IDs verbatim; discard Daily snapshots atomically."""
    with database.transaction() as con:
        if con.execute("SELECT 1 FROM app_migrations WHERE id=? AND completed", [MIGRATION]).fetchone():
            con.execute(PROVENANCE_SCHEMA)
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
        # Also support an early timestamped schema without gap-fill provenance.
        con.execute(PROVENANCE_SCHEMA)
        for table in RETIRED_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {table}")
        con.execute("INSERT INTO app_migrations VALUES (?, true) "
                    "ON CONFLICT(id) DO UPDATE SET completed=true", [MIGRATION])

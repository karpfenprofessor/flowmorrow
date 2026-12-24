"""One-time removal of retired Daily/Hourly source measurements and files."""

from pathlib import Path
import re
import warnings


MIGRATION = "retire_measurement_workflows_v1"
RAW_FILE = re.compile(
    r"(?:[0-9]+-[a-z_]+-(?:daily|monthly)-[0-9a-f]{64}\.csv"
    r"|geosphere-[0-9]+-weather-daily-[0-9a-f]{64}\.json"
    r"|[0-9a-f]{32}\.tmp)"
)
WEATHER_FILE = re.compile(r"(?:[0-9a-f]{64}\.json|[0-9a-f]{32}\.tmp)")
IMPORT_FILE = re.compile(r"(?:[0-9]+-discharge-hourly\.csv|station-manifest\.csv)")
SOURCE_TABLES = (
    "observations", "series", "hourly_observations", "hourly_series",
    "hourly_weather_chunks", "sync_items", "sync_runs",
)
FILE_SCOPES = (
    (("csv",), RAW_FILE),
    (("hourly", "weather", "raw"), WEATHER_FILE),
    (("hourly", "extracted"), IMPORT_FILE),
)


def _safe_directory(root, components):
    """Never traverse directory links or junctions, including the configured root."""
    directory = Path(root).absolute()
    for ancestor in (directory, *directory.parents):
        if ancestor.is_symlink() or ancestor.is_junction():
            return None
    for component in components:
        directory /= component
        if directory.is_symlink() or directory.is_junction():
            return None
    return directory


def retire_measurements(database):
    """Commit database cleanup once; retry failed file deletions on later startups.

    Filesystem deletion cannot be transactional with DuckDB. Record pending paths
    before removing source records so a crash never loses the cleanup inventory.
    Never trust old archive_path/source_path values as deletion targets.
    """
    database.execute("""
        CREATE TABLE IF NOT EXISTS app_migrations (
            id VARCHAR PRIMARY KEY, completed BOOLEAN DEFAULT false
        );
        CREATE TABLE IF NOT EXISTS legacy_cleanup_files (
            relative_path VARCHAR PRIMARY KEY
        );
    """)
    if database.query("SELECT 1 FROM app_migrations WHERE id=? AND completed", [MIGRATION]):
        return
    if not database.query("SELECT 1 FROM app_migrations WHERE id=?", [MIGRATION]):
        paths = []
        for components, pattern in FILE_SCOPES:
            directory = _safe_directory(database.directory, components)
            if directory is None:
                warnings.warn(f"Skipping legacy cleanup through directory link: {components}")
                continue
            # A listing error must not mark the inventory complete.
            if directory.exists():
                for path in directory.iterdir():
                    if (pattern.fullmatch(path.name) and not path.is_symlink()
                            and not path.is_junction() and path.is_file()):
                        paths.append(str(Path(*components) / path.name))
        with database.transaction() as con:
            for path in paths:
                con.execute("INSERT INTO legacy_cleanup_files VALUES (?) ON CONFLICT DO NOTHING", [path])
            for table in SOURCE_TABLES:
                if con.execute("SELECT 1 FROM information_schema.tables "
                               "WHERE table_schema='main' AND table_name=?", [table]).fetchone():
                    con.execute(f"DELETE FROM {table}")
            con.execute("ALTER TABLE river_stations DROP COLUMN IF EXISTS sync_enabled")
            con.execute("UPDATE stations SET status='discovered'")
            con.execute("INSERT INTO app_migrations (id) VALUES (?)", [MIGRATION])
    for row in database.query("SELECT relative_path FROM legacy_cleanup_files"):
        relative = Path(row["relative_path"])
        if (relative.is_absolute() or ".." in relative.parts
                or not any(relative.parts[:-1] == components and pattern.fullmatch(relative.name)
                           for components, pattern in FILE_SCOPES)):
            raise ValueError(f"Invalid legacy cleanup path: {relative}")
        directory = _safe_directory(database.directory, relative.parts[:-1])
        path = directory / relative.name if directory is not None else None
        try:
            if path is not None and not path.is_symlink() and not path.is_junction():
                path.unlink(missing_ok=True)
            else:
                warnings.warn(f"Skipping linked legacy cleanup path: {relative}")
        except OSError as exc:
            warnings.warn(f"Could not remove {relative}; will retry on next startup: {exc}")
            continue
        database.execute("DELETE FROM legacy_cleanup_files WHERE relative_path=?", [str(relative)])
    if not database.query("SELECT 1 FROM legacy_cleanup_files LIMIT 1"):
        database.execute("UPDATE app_migrations SET completed=true WHERE id=?", [MIGRATION])

"""One-time retirement of app-generated model artifacts, not arbitrary user files."""

from pathlib import Path
import re
import warnings

from flowmorrow.rivers import RIVERS
from flowmorrow.storage.legacy_cleanup import _safe_directory


MIGRATION = "retire_saved_models_v1"
ARTIFACT = re.compile(r"(?:current\.json|[0-9a-f]{32}\.(?:lightgbm\.txt|json\.tmp))")
CONFIG = re.compile(r"config-[0-9a-f]{24}")


def valid_path(relative):
    parts = relative.parts
    return (
        len(parts) in (5, 6)
        and parts[0] == "models" and parts[1] in RIVERS and parts[2] == "hourly"
        and re.fullmatch(r"[0-9]+", parts[3]) is not None
        and (len(parts) == 5 or CONFIG.fullmatch(parts[4]) is not None)
        and ARTIFACT.fullmatch(parts[-1]) is not None
    )


def inventory(root):
    for river in RIVERS:
        base = _safe_directory(root, ("models", river, "hourly"))
        if base is None or not base.exists():
            continue
        for station in base.iterdir():
            if not re.fullmatch(r"[0-9]+", station.name):
                continue
            directory = _safe_directory(root, ("models", river, "hourly", station.name))
            if directory is None or not directory.is_dir():
                continue
            directories = [directory]
            for entry in directory.iterdir():
                if CONFIG.fullmatch(entry.name):
                    config = _safe_directory(root, entry.relative_to(root).parts)
                    if config is not None and config.is_dir():
                        directories.append(config)
            for folder in directories:
                for path in folder.iterdir():
                    if (ARTIFACT.fullmatch(path.name) and not path.is_symlink()
                            and not path.is_junction() and path.is_file()):
                        yield str(path.relative_to(root))


def retire_models(database):
    """Inventory once, retry failures, and never repeat source measurement cleanup."""
    database.execute("""
        CREATE TABLE IF NOT EXISTS model_cleanup_files (
            relative_path VARCHAR PRIMARY KEY
        );
    """)
    if database.query("SELECT 1 FROM app_migrations WHERE id=? AND completed", [MIGRATION]):
        return
    if not database.query("SELECT 1 FROM app_migrations WHERE id=?", [MIGRATION]):
        paths = list(inventory(database.directory.absolute()))
        with database.transaction() as con:
            for relative in paths:
                con.execute("INSERT INTO model_cleanup_files VALUES (?) ON CONFLICT DO NOTHING",
                            [relative])
            con.execute("INSERT INTO app_migrations (id) VALUES (?)", [MIGRATION])
    for row in database.query("SELECT relative_path FROM model_cleanup_files"):
        relative = Path(row["relative_path"])
        if not valid_path(relative):
            raise ValueError(f"Invalid model cleanup path: {relative}")
        directory = _safe_directory(database.directory, relative.parts[:-1])
        path = directory / relative.name if directory is not None else None
        if path is None or path.is_symlink() or path.is_junction():
            warnings.warn(f"Skipping linked model cleanup path: {relative}")
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            warnings.warn(f"Could not remove {relative}; will retry on next startup: {exc}")
            continue
        database.execute("DELETE FROM model_cleanup_files WHERE relative_path=?", [str(relative)])
    if not database.query("SELECT 1 FROM model_cleanup_files LIMIT 1"):
        database.execute("UPDATE app_migrations SET completed=true WHERE id=?", [MIGRATION])

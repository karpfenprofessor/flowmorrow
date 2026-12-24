"""Restricted paths for app-generated catchment snapshots."""

from pathlib import Path


def checked_path(directory, *parts):
    """Reject links and Windows junctions before reading, writing or cleaning."""
    root = Path(directory).absolute()
    path = root.joinpath(*parts)
    if not path.is_relative_to(root) or ".." in path.relative_to(root).parts:
        raise ValueError("Invalid catchment path")
    for candidate in (*reversed(path.parents), path):
        if candidate.is_symlink() or candidate.is_junction():
            raise ValueError(f"Linked catchment path is not supported: {candidate}")
    return path

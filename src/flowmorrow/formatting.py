"""Small labels for station metadata and locally stored hourly measurements."""

import json


def station_status(station):
    """Display official provider status independently of catalogue eligibility."""
    metadata = station.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    if station.get("provider") == "geosphere" or station.get("kind") == "weather":
        active = metadata.get("is_active")
        if active is None:
            return "Unknown"
        return "Active" if active else "Inactive"
    if metadata.get("aufgelassen") is not None or station.get("closed"):
        return "Closed"
    return "Active"


def measurement_label(series):
    parameter = series.get("parameter")
    title = (parameter.replace("_", " ").capitalize() if parameter
             else series.get("series_id") or series["id"])
    details = series.get("unit")
    return f"{title} ({details})" if details else title

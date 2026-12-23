"""Read-only historical replay using the saved model's exact feature contract."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from flowmorrow.drainage import get_drainage
from flowmorrow.forecasting.training import (
    build_rows, load_model, read_snapshot, saved_model, saved_models,
)


def timestamp(value):
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
    return stamp


def model_options(database, river):
    options = []
    for target in get_drainage(river):
        manifest = saved_model(database, river, target)
        if manifest:
            options.append({
                "label": f"{manifest['inputs']['target']['station_name']} · {target}",
                "value": target,
            })
    return sorted(options, key=lambda row: row["label"])


def checked_manifest(database, river, target, model_file):
    manifest = next((row for row in saved_models(database, river, target)
                     if row["model_file"] == model_file), None)
    if not manifest:
        if saved_model(database, river, target):
            raise ValueError("The saved model changed. Reopen Evaluation to refresh it.")
        raise ValueError("No saved model for this station. Train a model first.")
    if manifest["model_file"] != model_file:
        raise ValueError("The saved model changed. Reopen Evaluation to refresh it.")
    if (manifest.get("feature_builder_version") != 1
            or manifest["river"] != river or manifest["target_station_id"] != target
            or manifest["frequency"] != "hourly" or manifest["time_basis"] != "UTC"):
        raise ValueError("This saved model is not compatible with hourly UTC replay.")
    return manifest


def snapshot_window(database, river, target, manifest, start, end):
    try:
        summary, inputs, observations = read_snapshot(
            database, river, target, manifest["preparation_run_id"], start=start, end=end,
            selected_series=[row["series_id"] for row in
                             [*manifest["inputs"]["upstream"], *manifest["inputs"]["weather"]]])
    except ValueError as exc:
        if "Preparation changed" in str(exc):
            raise ValueError("Preparation changed since this model was trained. "
                             "Retrain the model before replaying it.") from exc
        raise
    if inputs != manifest["inputs"]:
        raise ValueError("Prepared inputs differ from the saved model. Retrain the model.")
    return summary, inputs, observations


def chart_window(database, river, target, model_file, start_date, end_date):
    manifest = checked_manifest(database, river, target, model_file)
    start = timestamp(start_date).replace(hour=0, minute=0, second=0, microsecond=0)
    end = timestamp(end_date).replace(hour=0, minute=0, second=0, microsecond=0)
    if end < start:
        raise ValueError("The end date must be on or after the start date.")
    end += timedelta(hours=23)
    with database.lock:
        summary, inputs, observations = snapshot_window(database, river, target, manifest, start, end)
        # Reference traces never enter the saved model's feature builder.
        links = get_drainage(river)
        downstream = set()
        station = links.get(target)
        while station is not None and station not in downstream:
            downstream.add(station)
            station = links.get(station)
        reference = [row for row in summary["measurements"]
                     if row["station_id"] in downstream and row["kind"] == "water"
                     and row["parameter"] == "discharge" and row["unit"] in ("m³/s", "m3/s")
                     and row["valid_count"] > 0]
        inputs = {**inputs, "downstream": reference}
        if reference:
            ids = [row["series_id"] for row in reference]
            placeholders = ",".join("?" for _ in ids)
            extra = database.connection.execute(f"""
                SELECT series_id, observed_at, value, fill_method
                FROM prepared_observations
                WHERE river_id=? AND frequency='hourly' AND series_id IN ({placeholders})
                    AND observed_at BETWEEN ? AND ?
            """, [river, *ids, start, end]).fetchdf()
            observations = pd.concat([observations, extra], ignore_index=True)
    return manifest, inputs, observations, start, end


def date_window(manifest, start=None, end=None, direction=None):
    """Keep overlapping custom ranges; arrows open adjacent, bounded 10-day windows."""
    first, last = (timestamp(manifest[key]).date() for key in ("first_at", "last_at"))
    if start and end and timestamp(start).date() <= timestamp(end).date():
        start, end = timestamp(start).date(), timestamp(end).date()
        if direction == "previous":
            end = max(first, min(last, start - timedelta(days=1)))
            start = max(first, end - timedelta(days=9))
        elif direction == "next":
            start = min(last, max(first, end + timedelta(days=1)))
            end = min(last, start + timedelta(days=9))
        elif end >= first and start <= last:
            start, end = max(start, first), min(end, last)
        else:
            start, end = first, min(first + timedelta(days=9), last)
    else:
        start, end = first, min(first + timedelta(days=9), last)
    return start.isoformat(), end.isoformat()


def replay(database, river, target, model_file, cutoff):
    manifest = checked_manifest(database, river, target, model_file)
    cutoff = timestamp(cutoff)
    if cutoff.minute or cutoff.second or cutoff.microsecond:
        raise ValueError("Choose an hourly discharge point.")
    settings = manifest["settings"]
    start = cutoff - timedelta(hours=settings["history_hours"] - 1)
    end = cutoff + timedelta(hours=settings["max_lead_hours"])
    if start < timestamp(manifest["first_at"]) or end > timestamp(manifest["last_at"]):
        raise ValueError("This point needs the model's full history and future weather horizon "
                         f"({settings['history_hours']} hours of history, "
                         f"{settings['max_lead_hours']} hours ahead).")
    _, inputs, observations = snapshot_window(database, river, target, manifest, start, end)
    rows = build_rows(observations, inputs, settings, cutoff=cutoff)
    if len(rows["x"]) != settings["max_lead_hours"]:
        raise ValueError("No valid target discharge at this hour, or insufficient hourly history.")
    model, loaded = load_model(database, river, target, manifest["configuration_id"])
    if loaded["model_file"] != model_file:
        raise ValueError("The saved model changed. Reopen Evaluation to refresh it.")
    if (rows["feature_columns"] != manifest["feature_columns"]
            or model.feature_name() != manifest["feature_columns"]):
        raise ValueError("The saved model's feature order is incompatible. Retrain the model.")
    predicted = model.predict(rows["x"])
    if not np.all(np.isfinite(predicted)):
        raise ValueError("The model returned non-finite discharge predictions.")
    return {
        "cutoff": cutoff, "times": rows["target_time"], "predicted": predicted,
        "discharge_now": float(rows["discharge_now"][0]),
    }

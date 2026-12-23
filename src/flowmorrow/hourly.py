"""Offline imports of extracted hourly discharge files; no provider requests."""

import csv
from math import isfinite
from pathlib import Path
from threading import Lock

import pandas as pd

from flowmorrow.rivers import get_river


def lamah_metadata(row):
    """The extracted manifest's LamaH gauge ID identifies the original UTC dataset."""
    gauge = row.get("lamah_id") or ""
    if row.get("status") == "extracted" and gauge.isdecimal() and int(gauge) > 0:
        return {"dataset": "LamaH-CE", "lamah_id": gauge,
                "time_reference": "https://doi.org/10.5194/essd-13-4529-2021, section 4.1"}
    return None


def parse_hourly(path):
    """Keep source wall-clock times and quality fields without guessing a timezone."""
    raw = pd.read_csv(path, sep=";", dtype=str, keep_default_na=False,
                      encoding="utf-8-sig")
    required = {"YYYY", "MM", "DD", "hh", "mm", "qobs", "ckhs", "qceq", "qcol"}
    if not required <= set(raw.columns) or raw.empty:
        raise ValueError("Expected non-empty hourly discharge CSV")
    parts = raw[["YYYY", "MM", "DD", "hh", "mm"]].apply(pd.to_numeric, errors="raise")
    if not parts.map(isfinite).all().all() or (parts % 1 != 0).any().any():
        raise ValueError("Timestamp components must be finite integers")
    if not parts["hh"].between(0, 23).all() or not parts["mm"].eq(0).all():
        raise ValueError("Expected timestamps on whole hours (00:00–23:00)")
    timestamps = pd.to_datetime(parts.rename(columns={
        "YYYY": "year", "MM": "month", "DD": "day", "hh": "hour", "mm": "minute",
    }), errors="raise")
    if timestamps.duplicated().any():
        raise ValueError("Duplicate hourly timestamps")
    numeric = pd.to_numeric(raw["qobs"].replace("", None), errors="raise")
    if numeric.isin([float("inf"), float("-inf")]).any():
        raise ValueError("Infinite discharge value")
    # Negative discharge codes are missing, not negative flows; preserve the code.
    values = numeric.where(numeric >= 0)
    return pd.DataFrame({
        "observed_at": timestamps, "value": values, "original_value": raw["qobs"],
        "ckhs": raw["ckhs"], "qceq": raw["qceq"], "qcol": raw["qcol"],
    })


class HourlyImporter:
    """Serialize button imports; each file succeeds or retains its stored readings."""

    def __init__(self, database):
        self.database = database
        self.lock = Lock()

    def run(self, river):
        get_river(river)
        if not self.lock.acquire(blocking=False):
            return "An hourly import is already running."
        try:
            return self._run(river)
        finally:
            self.lock.release()

    def _run(self, river):
        directory = self.database.directory / "hourly" / "extracted"
        manifest = directory / "station-manifest.csv"
        try:
            with manifest.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                required = {"river", "ehyd_station_id", "status", "filename", "discharge_unit"}
                if not required <= set(reader.fieldnames or []):
                    raise ValueError("Missing manifest columns")
                entries = [row for row in reader if row["river"] == river]
            ids = [row["ehyd_station_id"] for row in entries]
            if len(ids) != len(set(ids)):
                raise ValueError("Duplicate station IDs in manifest")
        except (OSError, ValueError, UnicodeError, csv.Error) as exc:
            return f"Hourly import failed; stored data retained. {exc}"
        stations = {s["id"] for s in self.database.hourly_stations(river)
                    if s["kind"] == "water" and not s["closed"] and s["catalog_available"]}
        logs = []
        imported = 0
        for row in entries:
            sid = row["ehyd_station_id"]
            if row["status"] != "extracted":
                logs.append(f"{sid}: skipped ({row['status']}).")
                continue
            if sid not in stations:
                logs.append(f"{sid}: skipped (no exact active catchment station match).")
                continue
            try:
                filename = f"{sid}-discharge-hourly.csv"
                if row["filename"] != filename or Path(filename).name != filename:
                    raise ValueError("Unexpected filename")
                if row["discharge_unit"] not in ("m3/s", "m³/s"):
                    raise ValueError("Expected discharge unit m3/s")
                source = directory / filename
                if source.resolve().parent != directory.resolve():
                    raise ValueError("Source file must be inside the extracted directory")
                values = parse_hourly(source)
                self.database.import_hourly_values(sid, values, source, metadata=lamah_metadata(row))
                imported += 1
                logs.append(f"{sid}: imported {len(values):,} hourly readings.")
            except Exception as exc:
                logs.append(f"{sid}: failed; previous data retained. {exc}")
        return "\n".join([f"{river.title()}: imported {imported} file(s).", *logs]
                         if entries else [f"No manifest entries for {river}."])

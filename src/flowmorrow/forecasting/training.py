"""Prepared-snapshot training, chronological evaluation and atomic model publication."""

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from threading import Lock, RLock, Thread
from uuid import uuid4

import duckdb
import numpy as np
from lightgbm import Booster, LGBMRegressor, __version__ as lightgbm_version

from flowmorrow.drainage import get_drainage, upstream_gauges
from flowmorrow.rivers import get_river
from flowmorrow.storage.legacy_cleanup import _safe_directory


STEPS = (
    ("validate", "Check inputs", "Read a consistent saved hourly preparation."),
    ("features", "Build training rows", "72 hours of history and leads 1–60."),
    ("fit", "Train & evaluate", "Chronological holdout compared with persistence."),
    ("save", "Save model", "Publish a reloadable model and its input manifest together."),
)
SETTINGS = {"history_hours": 72, "max_lead_hours": 60, "cutoff_stride_hours": 7,
            "train_fraction": 0.8, "min_train_rows": 1000, "min_test_rows": 200}
MODEL_PARAMETERS = {"n_estimators": 150, "num_leaves": 15, "learning_rate": 0.05,
                    "min_child_samples": 30, "random_state": 42, "n_jobs": 2,
                    "verbosity": -1, "deterministic": True, "force_col_wise": True}


def target_options(summary, river):
    if summary and summary.get("source_type") == "lamah_b":
        return [{"label": row["station_name"], "value": row["station_id"]}
                for row in summary["measurements"]
                if row["station_id"] == summary["target_station_id"]
                and row["parameter"] == "qobs" and row["valid_count"] > 0]
    mapped = get_drainage(river)
    stations = {row["station_id"]: row["station_name"]
                for row in (summary or {}).get("measurements", [])
                if row["kind"] == "water" and row["parameter"] == "discharge"
                and row["valid_count"] > 0 and row["station_id"] in mapped}
    return [{"label": f"{name} · {sid}", "value": sid}
            for sid, name in sorted(stations.items(), key=lambda item: (item[1], item[0]))]


def selectable_measurements(summary, river, target):
    """Prepared predictors supported by the feature builder for this target."""
    if summary and summary.get("source_type") == "lamah_b":
        return sorted([row for row in summary["measurements"]
                       if row.get("role") == "predictor" and row["valid_count"] > 0
                       and row["parameter"] in ("qobs", "prec", "2m_temp", "swe")],
                      key=lambda row: row["series_id"])
    upstream = upstream_gauges(river, target)
    return sorted([
        row for row in (summary or {}).get("measurements", [])
        if row["valid_count"] > 0 and (
            row["kind"] == "water" and row["parameter"] == "discharge"
            and row["station_id"] in upstream
            or row["kind"] == "weather"
            and row["parameter"] in ("precipitation", "air_temperature"))
    ], key=lambda row: (row["parameter"], row["station_name"], row["series_id"]))


def configuration_id(inputs):
    series = sorted(row["series_id"] for row in
                    [inputs["target"], *inputs["upstream"], *inputs["weather"]])
    return sha256(json.dumps(series, separators=(",", ":")).encode()).hexdigest()[:24]


def configuration_label(manifest):
    inputs = manifest["inputs"]
    rows = [*inputs["upstream"], *inputs["weather"]]
    return ("Target discharge only" if not rows else " + ".join(
        f"{row['station_name']} · {row['parameter']}" for row in rows))


def resolve_inputs(summary, river, target, selected_series=None):
    """Use only the published snapshot, never current catalogue selections."""
    if summary and summary.get("source_type") == "lamah_b":
        if summary["time_basis"] != "UTC":
            raise ValueError("Training requires a UTC snapshot.")
        if target != summary["target_station_id"]:
            raise ValueError("Use the target saved in Preparation.")
        targets = [row for row in summary["measurements"]
                   if row.get("role") == "target" and row["station_id"] == target
                   and row["parameter"] == "qobs" and row["valid_count"] > 0]
        if len(targets) != 1:
            raise ValueError("Prepare exactly one valid target discharge series.")
        available = selectable_measurements(summary, river, target)
        ids = {row["series_id"] for row in available}
        selected = ids if selected_series is None else set(selected_series)
        if selected - ids:
            raise ValueError("Selected measurements are no longer available. Refresh the selection.")
        predictors = [row for row in available if row["series_id"] in selected]
        units = {"qobs": "m³/s", "prec": "mm", "2m_temp": "°C", "swe": "mm"}
        if any(row["unit"] != units[row["parameter"]] for row in [*targets, *predictors]):
            raise ValueError("Prepared inputs have unexpected units.")
        return {"target": targets[0],
                "upstream": [row for row in predictors if row["parameter"] == "qobs"],
                "weather": [row for row in predictors if row["kind"] == "weather"]}
    upstream = upstream_gauges(river, target)
    if not summary:
        raise ValueError("Prepare an hourly dataset first.")
    if summary["time_basis"] != "UTC":
        raise ValueError("Training requires hourly inputs with a confirmed UTC time basis.")
    measurements = summary["measurements"]
    if selected_series is not None:
        selected = set(selected_series)
        available = {row["series_id"] for row in selectable_measurements(summary, river, target)}
        if selected - available:
            raise ValueError("Selected measurements are no longer available. Refresh the selection.")
        measurements = [row for row in measurements if row["series_id"] in selected
                        or row["station_id"] == target and row["kind"] == "water"
                        and row["parameter"] == "discharge"]
        upstream = [sid for sid in upstream if any(
            row["station_id"] == sid and row["kind"] == "water"
            and row["parameter"] == "discharge" for row in measurements)]
    discharge = []
    missing = []
    for sid in [target, *upstream]:
        rows = [row for row in measurements if row["station_id"] == sid
                and row["kind"] == "water" and row["parameter"] == "discharge"
                and row["valid_count"] > 0]
        if not rows:
            missing.append(sid)
        elif len(rows) != 1:
            raise ValueError(f"Prepare exactly one discharge series for gauge {sid}.")
        elif rows[0]["unit"] not in ("m³/s", "m3/s"):
            raise ValueError(f"Gauge {sid} discharge must be in m³/s.")
        else:
            discharge.append(rows[0])
    if missing:
        raise ValueError("Missing prepared hourly discharge for gauges: " + ", ".join(missing)
                         + ". Include them in Preparation.")
    weather = sorted([row for row in measurements if row["kind"] == "weather"
                      and row["parameter"] in ("precipitation", "air_temperature")
                      and row["valid_count"] > 0], key=lambda row: row["series_id"])
    if selected_series is None and {row["parameter"] for row in weather} != {"precipitation", "air_temperature"}:
        raise ValueError("Prepare hourly precipitation and air temperature inputs.")
    seen = set()
    for row in weather:
        key = (row["station_id"], row["parameter"])
        if key in seen:
            raise ValueError("Prepare only one weather series per station and parameter.")
        seen.add(key)
        expected = "mm" if row["parameter"] == "precipitation" else "°C"
        if row["unit"] != expected:
            raise ValueError(f"Weather inputs must use {expected} for {row['parameter']}.")
    return {"target": discharge[0], "upstream": discharge[1:], "weather": weather}


def read_snapshot(database, river, target, expected_run, *, start=None, end=None,
                  selected_series=None):
    """Copy under the shared lock; feature building and fitting never hold it."""
    with database.lock:
        summary = database.prepared_summary(river)
        if not summary or summary["run_id"] != expected_run:
            raise ValueError("Preparation changed. Refresh the target selection and try again.")
        inputs = resolve_inputs(summary, river, target, selected_series)
        series = [inputs["target"], *inputs["upstream"], *inputs["weather"]]
        ids = [row["series_id"] for row in series]
        placeholders = ",".join("?" for _ in ids)
        bounds = ""
        parameters = [river, *ids]
        if start is not None and end is not None:
            bounds = " AND observed_at BETWEEN ? AND ?"
            parameters.extend([start, end])
        # pandas is only the transport into an isolated in-memory DuckDB connection.
        # All feature calculations below are SQL, not DataFrame transformations.
        observations = database.connection.execute(f"""
            SELECT series_id, observed_at, value
            FROM prepared_observations
            WHERE river_id=? AND series_id IN ({placeholders}) {bounds}
        """, parameters).fetchdf()
    return summary, inputs, observations


def build_rows(observations, inputs, settings=None, *, cutoff=None):
    """Shared training/replay features; replay keeps leads without observed labels."""
    settings = {**SETTINGS, **(settings or {})}
    history, horizon, stride = (settings[key] for key in
                                ("history_hours", "max_lead_hours", "cutoff_stride_hours"))
    if history < 72 or not 1 <= horizon <= 60 or stride < 1:
        raise ValueError("Invalid history, forecast horizon or cutoff stride.")
    series = [inputs["target"], *inputs["upstream"], *inputs["weather"]]
    lamah = inputs["target"]["parameter"] == "qobs"
    parameters = {"qobs": "discharge", "prec": "precipitation",
                  "2m_temp": "air_temperature", "swe": "swe"}
    series = [{**row, "parameter": parameters.get(row["parameter"], row["parameter"])}
              for row in series]
    if observations.empty:
        raise ValueError("The prepared snapshot has no usable hourly observations.")
    with duckdb.connect(":memory:") as con:
        con.register("raw_snapshot", observations)
        # LamaH values describe [timestamp, timestamp + 1h). Issue a forecast
        # only after that interval ends; source/saved timestamps stay unchanged.
        shift = " + INTERVAL '1 hour'" if lamah else ""
        con.execute(f"""
            CREATE TABLE snapshot AS SELECT series_id, observed_at{shift} AS observed_at,
                CASE WHEN isfinite(value) THEN value END AS value FROM raw_snapshot
        """)
        con.execute("""
            CREATE TABLE calendar AS
            SELECT stamp AS observed_at FROM generate_series(
                (SELECT min(observed_at) FROM snapshot),
                (SELECT max(observed_at) FROM snapshot), INTERVAL '1 hour') AS t(stamp)
        """)
        pivots = []
        params = []
        for i, row in enumerate(series):
            pivots.append(f"max(value) FILTER (WHERE series_id=?) AS v{i}")
            params.append(row["series_id"])
        con.execute(f"""
            CREATE TABLE wide AS
            SELECT c.observed_at, {', '.join(pivots)}
            FROM calendar c LEFT JOIN snapshot s USING (observed_at)
            GROUP BY c.observed_at
        """, params)
        past = []
        feature_names = []
        upstream_features = []

        def feature(expression, name, upstream=False):
            past.append(f"{expression} AS {name}")
            feature_names.append(name)
            if upstream:
                upstream_features.append(name)

        for i, row in enumerate(series):
            prefix = f"s{i}"
            upstream = row["series_id"] in {r["series_id"] for r in inputs["upstream"]}
            if row["parameter"] == "discharge":
                for lag in (0, 1, 3, 6, 12, 24, 48, 71):
                    feature(f"lag(v{i}, {lag}) OVER hours", f"{prefix}_q_lag_{lag}h", upstream)
                feature(f"v{i} - lag(v{i}, 3) OVER hours", f"{prefix}_q_change_3h", upstream)
            elif row["parameter"] == "precipitation":
                for window in (6, 24, 72):
                    frame = f"OVER (ORDER BY observed_at ROWS BETWEEN {window - 1} PRECEDING AND CURRENT ROW)"
                    feature(f"CASE WHEN count(v{i}) {frame}={window}"
                            f" THEN sum(v{i}) {frame} END", f"{prefix}_rain_past_{window}h")
            elif row["parameter"] == "swe":
                feature(f"v{i}", f"{prefix}_swe_now")
                feature(f"v{i} - lag(v{i}, 24) OVER hours", f"{prefix}_swe_change_24h")
            else:
                feature(f"v{i}", f"{prefix}_temperature_now")
                for window in (24, 72):
                    frame = (f"OVER (ORDER BY observed_at ROWS BETWEEN "
                             f"{window - 1} PRECEDING AND CURRENT ROW)")
                    feature(f"CASE WHEN count(v{i}) {frame}={window} THEN avg(v{i}) {frame} END",
                            f"{prefix}_temperature_past_{window}h")
        con.execute(f"""
            CREATE TABLE past AS
            SELECT observed_at, v0 AS discharge_now, {', '.join(past)}
            FROM wide WINDOW hours AS (ORDER BY observed_at)
        """)
        blocks = []
        future_names = []
        cutoff_filter = (
            "p.observed_at = ?" if cutoff is not None else
            f"date_diff('hour', (SELECT min(observed_at) FROM wide), p.observed_at) % {stride}=0"
        )
        label_filter = "" if cutoff is not None else "AND isfinite(f.target)"
        for lead in range(1, horizon + 1):
            future = [f"lead(v0, {lead}) OVER hours AS target"]
            names = []
            for i, row in enumerate(series):
                if row["kind"] != "weather" or row["parameter"] == "swe":
                    continue
                frame = f"OVER (ORDER BY observed_at ROWS BETWEEN 1 FOLLOWING AND {lead} FOLLOWING)"
                if row["parameter"] == "precipitation":
                    future.append(
                        f"CASE WHEN count(v{i}) {frame}={lead} THEN sum(v{i}) {frame} END"
                        f" AS s{i}_rain_to_lead")
                    names.append(f"s{i}_rain_to_lead")
                else:
                    future.append(f"lead(v{i}, {lead}) OVER hours AS s{i}_temperature_at_lead")
                    names.append(f"s{i}_temperature_at_lead")
            future_names = names
            block = con.execute(f"""
                WITH future AS (
                    SELECT observed_at, {', '.join(future)}
                    FROM wide WINDOW hours AS (ORDER BY observed_at)
                )
                SELECT p.observed_at AS cutoff_time,
                    p.observed_at + INTERVAL '{lead} hours' AS target_time,
                    f.target, p.discharge_now, {lead}::DOUBLE AS lead_hour,
                    {', '.join(['p.' + name for name in feature_names]
                               + ['f.' + name for name in names])}
                FROM past p JOIN future f USING (observed_at)
                WHERE p.observed_at >= (SELECT min(observed_at) FROM wide) + INTERVAL '{history - 1} hours'
                    AND {cutoff_filter}
                    {label_filter} AND isfinite(p.discharge_now)
                ORDER BY p.observed_at
            """, [cutoff] if cutoff is not None else []).fetchnumpy()
            blocks.append(block)
        columns = ["lead_hour", *feature_names, *future_names]

        def values(block, name):
            array = block[name]
            return array.filled(np.nan) if np.ma.isMaskedArray(array) else array

        x = np.concatenate([np.column_stack([values(block, name) for name in columns])
                            for block in blocks]).astype(np.float32)
        result = {name: np.concatenate([values(block, name) for block in blocks])
                  for name in ("cutoff_time", "target_time", "target", "discharge_now")}
        result.update(x=x, feature_columns=columns, upstream_features=upstream_features)
        result["future_features"] = future_names
        return result


def _mae(actual, predicted):
    return float(np.mean(np.abs(actual - predicted)))


def row_counts(rows, summary, settings=None):
    """Count lead rows and distinct issue times; never call rows independent events."""
    settings = {**SETTINGS, **(settings or {})}
    first = datetime.fromisoformat(summary["first_day"])
    last = datetime.fromisoformat(summary["last_day"])
    split = first + (last - first) * settings["train_fraction"]
    train = rows["target_time"] < np.datetime64(split)
    test = rows["cutoff_time"] >= np.datetime64(split)
    return {
        "split_at": split.isoformat(), "train_rows": int(train.sum()), "test_rows": int(test.sum()),
        "train_cutoffs": len(np.unique(rows["cutoff_time"][train])),
        "test_cutoffs": len(np.unique(rows["cutoff_time"][test])),
        "sufficient": bool(train.sum() >= settings["min_train_rows"]
                           and test.sum() >= settings["min_test_rows"]),
    }


def fit_model(rows, summary, settings=None, report=None, *, history_only=False):
    settings = {**SETTINGS, **(settings or {})}
    report = report or (lambda message: None)
    counts = row_counts(rows, summary, settings)
    split = datetime.fromisoformat(counts["split_at"])
    train = rows["target_time"] < np.datetime64(split)
    test = rows["cutoff_time"] >= np.datetime64(split)
    if train.sum() < settings["min_train_rows"] or test.sum() < settings["min_test_rows"]:
        raise ValueError("Not enough usable history for chronological training and evaluation "
                         f"({train.sum():,} training rows, {test.sum():,} holdout rows). "
                         "Prepare a longer hourly history.")
    keep = [i for i, name in enumerate(rows["feature_columns"])
            if not history_only or name not in rows.get("future_features", [])]
    columns = [rows["feature_columns"][i] for i in keep]
    x, y = rows["x"][:, keep], rows["target"]
    model = LGBMRegressor(**MODEL_PARAMETERS)
    model.fit(x[train], y[train], feature_name=columns)
    predicted = model.booster_.predict(x[test])
    baseline = rows["discharge_now"][test]
    leads = x[test, 0].astype(int)
    metrics = {
        **counts,
        "mae": _mae(y[test], predicted), "persistence_mae": _mae(y[test], baseline),
        "by_lead": {str(lead): {"mae": _mae(y[test][leads == lead], predicted[leads == lead]),
                                "persistence_mae": _mae(y[test][leads == lead], baseline[leads == lead])}
                    for lead in sorted(set(leads))},
    }
    # Define a high-flow threshold using training labels only. Require several
    # separate events rather than treating many leads from one flood as events.
    high = y[test] >= np.quantile(y[train], 0.95)
    times = np.unique(rows["target_time"][test][high])
    event_count = (1 + int(np.sum(np.diff(times) > np.timedelta64(60, "h")))) if len(times) else 0
    metrics["upstream_comparison"] = {"status": "insufficient_events", "event_count": event_count}
    if (summary.get("source_type") != "lamah_b"
            and rows["upstream_features"] and event_count >= 3):
        keep = [i for i, name in enumerate(columns)
                if name not in rows["upstream_features"]]
        without = LGBMRegressor(**MODEL_PARAMETERS)
        without.fit(x[train][:, keep], y[train])
        metrics["upstream_comparison"].update(
            status="evaluated", high_flow_mae=_mae(y[test][high], predicted[high]),
            without_upstream_mae=_mae(y[test][high], without.booster_.predict(x[test][:, keep])[high]))
    elif not rows["upstream_features"]:
        metrics["upstream_comparison"]["status"] = "no_upstream_gauges"
    report(f"Holdout MAE {metrics['mae']:.3f} m³/s; persistence {metrics['persistence_mae']:.3f} m³/s. "
           "Refitting on all usable rows.")
    model.fit(x, y, feature_name=columns)
    return model, metrics


def model_directory(database, river, target):
    get_river(river)
    if not isinstance(target, str) or not re.fullmatch(r"[0-9]+", target):
        raise ValueError("Invalid target station ID.")
    directory = _safe_directory(database.directory, ("models", river, "hourly", target))
    if directory is None:
        raise ValueError("Model directories must not traverse links or junctions.")
    return directory


def saved_models(database, river, target):
    if not target or not re.fullmatch(r"[0-9]+", target):
        return []
    directory = model_directory(database, river, target)
    paths = [directory / "current.json", *sorted(directory.glob("config-*/current.json"))]
    models = {}
    for path in paths:
        if (path.parent.is_symlink() or path.parent.is_junction()
                or path.is_symlink() or path.is_junction()):
            continue
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        manifest["model_path"] = str(path.parent / manifest["model_file"])
        if "inputs" in manifest:
            manifest["configuration_id"] = configuration_id(manifest["inputs"])
        key = manifest.get("configuration_id", "legacy")
        models[key] = manifest
    return sorted(models.values(), key=lambda row: row.get("trained_at", ""), reverse=True)


def saved_model(database, river, target, config_id=None):
    return next((model for model in saved_models(database, river, target)
                 if config_id is None or model.get("configuration_id") == config_id), None)


def load_model(database, river, target, config_id=None, *, history_only=False):
    manifest = saved_model(database, river, target, config_id)
    if not manifest:
        raise ValueError("No saved model for this station.")
    if history_only:
        if "history_model_file" not in manifest:
            raise ValueError("No history-only model for this selection.")
        path = model_directory(database, river, target) / (
            f"config-{manifest['configuration_id']}") / manifest["history_model_file"]
        manifest = {**manifest, "model_path": str(path),
                    "feature_columns": manifest["history_feature_columns"],
                    "metrics": manifest["metrics"]["history_only"]}
    return Booster(model_file=manifest["model_path"]), manifest


def publish_model(database, river, target, model, manifest, run_id, *, history_model=None):
    directory = model_directory(database, river, target)
    config_id = configuration_id(manifest["inputs"]) if "inputs" in manifest else None
    if config_id:
        directory = directory / f"config-{config_id}"
        manifest = {**manifest, "configuration_id": config_id}
        if directory.is_symlink() or directory.is_junction():
            raise ValueError("Model directories must not be links or junctions.")
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{run_id}.lightgbm.txt"
    temporary = directory / f"{run_id}.json.tmp"
    try:
        model.booster_.save_model(str(directory / filename))
        if history_model is not None:
            history_file = f"{run_id}.history.lightgbm.txt"
            history_model.booster_.save_model(str(directory / history_file))
            manifest = {**manifest, "history_model_file": history_file}
        # A manifest is the commit pointer: readers see either the previous
        # complete artifact or the new one, never a mismatched model/manifest pair.
        manifest = {**manifest, "model_file": filename}
        temporary.write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(temporary, directory / "current.json")
    finally:
        temporary.unlink(missing_ok=True)
    warnings = []
    try:
        for path in directory.iterdir():
            # Only UUID-named artifacts produced by our training worker belong
            # to this cleanup. Never recurse or remove unrelated user files.
            if (path.name not in (filename, manifest.get("history_model_file"))
                    and re.fullmatch(r"[0-9a-f]{32}\.(?:history\.)?lightgbm\.txt", path.name)
                    and not path.is_symlink() and not path.is_junction() and path.is_file()):
                try:
                    path.unlink()
                except OSError as exc:
                    warnings.append(f"Could not remove older model {path.name}: {exc}")
    except OSError as exc:
        warnings.append(f"Could not finish older-model cleanup: {exc}")
    saved = saved_model(database, river, target, config_id)
    saved["cleanup_warnings"] = warnings
    return saved


class TrainingManager:
    """One local worker, with progress reads independent of the database lock."""

    def __init__(self, database):
        self.database = database
        self.guard = Lock()
        self.state_lock = RLock()
        self.states = {}

    @property
    def busy(self):
        return self.guard.locked()

    def snapshot(self, river, target):
        with self.state_lock:
            return deepcopy({"run": self.states.get((river, target)), "busy": self.busy})

    def start(self, river, target, preparation_run, background=True,
              selected_series=None):
        model_directory(self.database, river, target)
        if not preparation_run:
            raise ValueError("Prepare an hourly dataset first.")
        if not self.guard.acquire(blocking=False):
            raise ValueError("A model is already training. Wait for it to finish.")
        key, run_id = (river, target), uuid4().hex
        with self.state_lock:
            self.states[key] = {
                "id": run_id, "river": river, "target": target, "preparation_run": preparation_run,
                "selected_series": deepcopy(selected_series),
                "status": "running", "message": "Starting training…", "events": [],
                "started_at": datetime.now(timezone.utc).isoformat(),
                "steps": [{"id": sid, "title": title, "description": description,
                           "status": "pending", "message": description}
                          for sid, title, description in STEPS],
            }
        try:
            if background:
                Thread(target=self._run, args=(key, run_id, preparation_run), daemon=True).start()
            else:
                self._run(key, run_id, preparation_run)
        except BaseException:
            self.guard.release()
            raise
        return run_id

    def _report(self, key, step_id, status, message):
        with self.state_lock:
            state = self.states[key]
            next(step for step in state["steps"] if step["id"] == step_id).update(
                status=status, message=message)
            state["message"] = message
            state["events"].append({"time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                                    "status": status, "message": message})

    def _run(self, key, run_id, preparation_run):
        river, target = key
        try:
            self._report(key, "validate", "running", "Reading the saved hourly preparation…")
            selected = self.states[key]["selected_series"]
            kwargs = {"selected_series": selected} if selected is not None else {}
            summary, inputs, observations = read_snapshot(
                self.database, river, target, preparation_run, **kwargs)
            self._report(key, "validate", "completed",
                         f"Snapshot {summary['run_id']} · {len(inputs['upstream'])} upstream gauges.")
            self._report(key, "features", "running", "Building historical cutoff/lead rows in DuckDB…")
            rows = build_rows(observations, inputs)
            self._report(key, "features", "completed", f"{len(rows['target']):,} usable rows.")
            self._report(key, "fit", "running", "Fitting LightGBM and checking the chronological holdout…")
            model, metrics = fit_model(rows, summary, report=lambda message:
                                        self._report(key, "fit", "running", message))
            history_model = None
            if summary.get("source_type") == "lamah_b":
                self._report(key, "fit", "running", "Training the history-only comparison on identical rows…")
                history_model, history_metrics = fit_model(rows, summary, history_only=True)
                metrics["history_only"] = history_metrics
            self._report(key, "fit", "completed",
                         f"Holdout MAE {metrics['mae']:.3f}; persistence {metrics['persistence_mae']:.3f} m³/s.")
            self._report(key, "save", "running", "Writing model and input manifest…")
            manifest = {
                "format_version": 2 if history_model is not None else 1,
                "feature_builder_version": 2 if history_model is not None else 1,
                "river": river, "frequency": "hourly", "target_station_id": target,
                "trained_at": datetime.now(timezone.utc).isoformat(), "preparation_run_id": summary["run_id"],
                "first_at": summary["first_day"], "last_at": summary["last_day"], "time_basis": "UTC",
                "inputs": inputs, "settings": SETTINGS, "model_parameters": MODEL_PARAMETERS,
                "feature_columns": rows["feature_columns"], "metrics": metrics,
                "series_order": [row["series_id"] for row in
                                 [inputs["target"], *inputs["upstream"], *inputs["weather"]]],
                "lightgbm_version": lightgbm_version,
                "weather_mode": "Historical future reanalysis as forecast proxy; not live forecast accuracy",
                "missing_policy": "Missing predictors retained as NaN; missing target/cutoff discharge excluded; no filling.",
                "cutoff_time_basis": "End of last observed hourly interval" if history_model is not None
                                     else "Legacy observation timestamp",
                "future_feature_columns": rows["future_features"],
                "history_feature_columns": [name for name in rows["feature_columns"]
                                            if name not in rows["future_features"]],
                "training_rows": len(rows["target"]),
            }
            saved = publish_model(self.database, river, target, model, manifest, run_id,
                                  history_model=history_model)
            warning = " ".join(saved["cleanup_warnings"])
            self._report(key, "save", "completed",
                         f"Saved {saved['model_path']}" + (f". Cleanup warning: {warning}" if warning else ""))
            with self.state_lock:
                self.states[key].update(status="success", message="Training complete."
                                        + (f" Cleanup warning: {warning}" if warning else ""))
        except Exception as exc:
            with self.state_lock:
                state = self.states[key]
                active = next((step for step in state["steps"] if step["status"] == "running"),
                              state["steps"][0])
                self._report(key, active["id"], "failed", str(exc))
                state.update(status="failed", message=str(exc))
        finally:
            with self.state_lock:
                self.states[key]["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.guard.release()

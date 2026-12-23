"""Local preparation validation and observable background workflow."""

from copy import deepcopy
from datetime import date, datetime, timezone, timedelta
from threading import Lock, RLock, Thread
from uuid import uuid4

from flowmorrow.rivers import RIVERS, get_river


STEPS = (
    ("validate", "Validate inputs", "Check measurements and their common time range."),
    ("trim", "Trim & align", "Build one shared calendar, making gaps explicit."),
    ("fill", "Fill gaps", "Fill hourly weather gaps with donors, temperature interpolation and precipitation zeros."),
    ("save", "Save preparation", "Replace this river and frequency’s dataset only after success."),
)


def check_frequency(frequency):
    if frequency not in ("daily", "hourly"):
        raise ValueError("Choose daily or hourly preparation.")
    return frequency


def step_count(start, end, frequency):
    interval = timedelta(hours=1) if frequency == "hourly" else timedelta(days=1)
    return (end - start) // interval + 1


def common_range(measurements, selected_ids, frequency="daily"):
    """Validate the entire selection, returning its inclusive overlapping dates or hours."""
    check_frequency(frequency)
    selected_ids = set(selected_ids or [])
    if not selected_ids:
        raise ValueError(f"Select at least one {frequency} measurement.")
    by_id = {row["id"]: row for row in measurements}
    if not selected_ids <= by_id.keys():
        raise ValueError("Some inputs are no longer available for this river’s selected stations. "
                         "Refresh your selection.")
    rows = [by_id[sid] for sid in sorted(selected_ids)]
    if any(not row["first_day"] or not row["last_day"] for row in rows):
        raise ValueError("Every selected measurement needs at least one stored valid reading.")
    if frequency == "hourly":
        bases = {row.get("time_basis") or "unspecified wall-clock" for row in rows}
        if len(bases) > 1:
            raise ValueError("Hourly inputs have incompatible time bases. Confirm the discharge "
                             "timezone before aligning it with UTC weather.")
    parse = datetime.fromisoformat if frequency == "hourly" else date.fromisoformat
    start = max(parse(row["first_day"]) for row in rows)
    end = min(parse(row["last_day"]) for row in rows)
    if start > end:
        raise ValueError("The selected measurements have no overlapping date range.")
    return start, end


class PreparationManager:
    """One local worker; progress never needs the worker's database lock."""

    def __init__(self, database):
        self.database = database
        self.guard = Lock()
        self.state_lock = RLock()
        self.states = {}
        self.saved = {(river, frequency): database.prepared_summary(river, frequency)
                      for river in RIVERS for frequency in ("daily", "hourly")}

    @property
    def busy(self):
        return self.guard.locked()

    def snapshot(self, river, frequency="daily"):
        get_river(river)
        check_frequency(frequency)
        key = (river, frequency)
        with self.state_lock:
            return deepcopy({"run": self.states.get(key), "saved": self.saved.get(key),
                             "busy": self.busy})

    def start(self, selected_ids, river="gail", background=True, frequency="daily"):
        get_river(river)
        check_frequency(frequency)
        ids = sorted(set(selected_ids or []))
        if not ids:
            raise ValueError(f"Select at least one {frequency} measurement.")
        if not self.guard.acquire(blocking=False):
            raise ValueError("A preparation is already running. Wait for it to finish.")
        run_id = uuid4().hex
        with self.state_lock:
            self.states[(river, frequency)] = {
                "id": run_id, "river": river, "frequency": frequency,
                "status": "running", "selected_ids": ids,
                "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None,
                "message": "Preparing selected measurements…", "events": [],
                "steps": [{"id": sid, "title": title, "description": description,
                           "status": "pending", "message": description}
                          for sid, title, description in STEPS],
            }
        try:
            if background:
                Thread(target=self._run, args=(ids, river, run_id, frequency), daemon=True).start()
            else:
                self._run(ids, river, run_id, frequency)
        except BaseException:
            if self.busy:
                self.guard.release()
            raise
        return run_id

    def _report(self, key, step_id, status, message):
        with self.state_lock:
            state = self.states[key]
            step = next(step for step in state["steps"] if step["id"] == step_id)
            step.update(status=status, message=message)
            state["message"] = message
            state["events"].append({
                "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                "step": step_id, "status": status, "message": message,
            })

    def _run(self, ids, river, run_id, frequency):
        key = (river, frequency)
        try:
            summary = self.database.prepare_measurements(
                ids, river, run_id,
                report=lambda *args: self._report(key, *args), frequency=frequency)
            with self.state_lock:
                self.saved[key] = summary
                self.states[key].update(status="success", message="Preparation complete.")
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

"""Local preparation validation and observable background workflow."""

from copy import deepcopy
from datetime import date, datetime, timezone
from threading import Lock, RLock, Thread
from uuid import uuid4

from flowmorrow.rivers import RIVERS, get_river


STEPS = (
    ("validate", "Validate inputs", "Check daily measurements and their common date range."),
    ("trim", "Trim & align", "Build one daily calendar, preserving gaps as missing values."),
    ("save", "Save preparation", "Replace this river’s prepared dataset only after success."),
)


def common_range(measurements, selected_ids):
    """Validate the entire selection, returning its inclusive overlapping dates."""
    selected_ids = set(selected_ids or [])
    if not selected_ids:
        raise ValueError("Select at least one daily measurement.")
    by_id = {row["id"]: row for row in measurements}
    if not selected_ids <= by_id.keys():
        raise ValueError("Some inputs are no longer available for this river’s selected stations. "
                         "Refresh your selection.")
    rows = [by_id[sid] for sid in sorted(selected_ids)]
    if any(not row["first_day"] or not row["last_day"] for row in rows):
        raise ValueError("Every selected measurement needs at least one stored valid reading.")
    start = max(date.fromisoformat(row["first_day"]) for row in rows)
    end = min(date.fromisoformat(row["last_day"]) for row in rows)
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
        self.saved = {river: database.prepared_summary(river) for river in RIVERS}

    @property
    def busy(self):
        return self.guard.locked()

    def snapshot(self, river):
        get_river(river)
        with self.state_lock:
            return deepcopy({"run": self.states.get(river), "saved": self.saved.get(river),
                             "busy": self.busy})

    def start(self, selected_ids, river="gail", background=True):
        get_river(river)
        ids = sorted(set(selected_ids or []))
        if not ids:
            raise ValueError("Select at least one daily measurement.")
        if not self.guard.acquire(blocking=False):
            raise ValueError("A preparation is already running. Wait for it to finish.")
        run_id = uuid4().hex
        with self.state_lock:
            self.states[river] = {
                "id": run_id, "river": river, "status": "running", "selected_ids": ids,
                "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None,
                "message": "Preparing selected measurements…", "events": [],
                "steps": [{"id": sid, "title": title, "description": description,
                           "status": "pending", "message": description}
                          for sid, title, description in STEPS],
            }
        try:
            if background:
                Thread(target=self._run, args=(ids, river, run_id), daemon=True).start()
            else:
                self._run(ids, river, run_id)
        except BaseException:
            if self.busy:
                self.guard.release()
            raise
        return run_id

    def _report(self, river, step_id, status, message):
        with self.state_lock:
            state = self.states[river]
            step = next(step for step in state["steps"] if step["id"] == step_id)
            step.update(status=status, message=message)
            state["message"] = message
            state["events"].append({
                "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                "step": step_id, "status": status, "message": message,
            })

    def _run(self, ids, river, run_id):
        try:
            summary = self.database.prepare_measurements(
                ids, river, run_id,
                report=lambda *args: self._report(river, *args))
            with self.state_lock:
                self.saved[river] = summary
                self.states[river].update(status="success", message="Preparation complete.")
        except Exception as exc:
            with self.state_lock:
                state = self.states[river]
                active = next((step for step in state["steps"] if step["status"] == "running"),
                              state["steps"][0])
                self._report(river, active["id"], "failed", str(exc))
                state.update(status="failed", message=str(exc))
        finally:
            with self.state_lock:
                self.states[river]["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.guard.release()

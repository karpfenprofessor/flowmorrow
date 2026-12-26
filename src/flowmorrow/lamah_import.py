"""One local LamaH import worker, with lock-independent progress polling."""

from copy import deepcopy
from threading import Lock, RLock, Thread
from uuid import uuid4

from flowmorrow.rivers import get_river
from flowmorrow.storage.lamah_measurements import import_lamah_b, latest_imports


class LamaHImportManager:
    def __init__(self, database):
        self.database = database
        self.guard = Lock()
        self.state_lock = RLock()
        self.states = latest_imports(database)

    @property
    def busy(self):
        return self.guard.locked()

    def snapshot(self, river):
        get_river(river)
        with self.state_lock:
            return deepcopy({"run": self.states.get(river), "busy": self.busy})

    def start(self, river, background=True):
        get_river(river)
        if not self.guard.acquire(blocking=False):
            raise ValueError("A LamaH import is already running. Wait for it to finish.")
        run_id = uuid4().hex
        with self.state_lock:
            self.states[river] = {"id": run_id, "river_id": river, "status": "running", "log": ""}
        try:
            if background:
                Thread(target=self._run, args=(river, run_id), daemon=True).start()
            else:
                self._run(river, run_id)
        except BaseException:
            with self.state_lock:
                self.states[river].update(status="failed", log="Could not start import worker.")
            self.guard.release()
            raise
        return run_id

    def _run(self, river, run_id):
        def report(message):
            with self.state_lock:
                state = self.states[river]
                state["log"] += message + "\n"

        status = "failed"
        try:
            import_lamah_b(self.database, river, report, run_id)
            status = "success"
        except Exception as exc:
            status = "failed"
            report(str(exc))
        finally:
            with self.state_lock:
                self.states[river]["status"] = status
            self.guard.release()

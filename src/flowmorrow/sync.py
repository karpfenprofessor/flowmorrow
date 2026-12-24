"""Single background station-discovery worker; no measurement downloads."""

from threading import Lock, Thread
from uuid import uuid4

from flowmorrow.providers.catchment import CatchmentClient
from flowmorrow.providers.ehyd import EhydClient
from flowmorrow.storage.database import now
from flowmorrow.rivers import get_river


class DiscoveryManager:
    def __init__(self, database, client_factory=CatchmentClient):
        self.database = database
        self.client_factory = client_factory
        self.catalog_version = getattr(client_factory, "catalog_version", 1)
        self.guard = Lock()

    @property
    def busy(self):
        return self.guard.locked()

    def start_discovery(self, river="gail", automatic=False):
        return self._begin_discovery(river, background=True, automatic=automatic)

    def discover_now(self, river="gail"):
        return self._begin_discovery(river, background=False)

    def reload_stations(self, river, background=True):
        return self._begin_discovery(river, background=background)

    def _begin_discovery(self, river, background, automatic=False):
        config = get_river(river)
        if not self.guard.acquire(blocking=False):
            return False
        try:
            db = self.database
            if automatic and db.query(
                "SELECT id FROM discovery_runs WHERE river_id=? AND catalog_version>=? LIMIT 1",
                [river, self.catalog_version],
            ):
                self.guard.release()
                return False
            run_id = uuid4().hex
            db.execute("""INSERT INTO discovery_runs
                       (id, started_at, finished_at, status, message, river_id, catalog_version)
                       VALUES (?, ?, NULL, 'running', ?, ?, ?)""",
                       [run_id, now(), f"Discovering {config.label} catchment stations…", river,
                        self.catalog_version])
            db.log_discovery(run_id, f"Querying available stations in the {config.label} catchment area…")
            if background:
                Thread(target=self._discover, args=(run_id, river), daemon=True).start()
        except BaseException:
            self.guard.release()
            raise
        if not background:
            self._discover(run_id, river)
        return True

    def _discover(self, run_id, river):
        db = self.database
        client = None
        try:
            client = self.client_factory()
            if isinstance(client, EhydClient):
                client.catchment_directory = db.directory
                client.catchment_log = lambda message: db.log_discovery(run_id, message)
            stations = client.discover(river)
            db.save_stations(stations, river, kinds=getattr(client, "discovered_kinds", None),
                             unavailable_ids=getattr(client, "unavailable_station_ids", ()))
            active = [s for s in stations if not s.get("closed") and s.get("catalog_available", True)]
            errors = list(getattr(client, "discovery_errors", []))
            for error in errors:
                db.log_discovery(run_id, error + "; previous memberships and selections retained.")
            for station in active:
                db.log_discovery(run_id, f"Found {station['name']} ({station['id']}).")
            status = "partial" if errors else "success"
            message = (f"{len(active)} stations discovered; matching selections retained, "
                       "new stations start unselected."
                       + (" Catalogue errors: " + "; ".join(errors) if errors else ""))
        except Exception as exc:
            status, message = "failed", str(exc)
        finally:
            try:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            finally:
                try:
                    db.log_discovery(run_id, f"Discovery {status}: {message}")
                    db.execute("""
                        UPDATE discovery_runs SET finished_at=?, status=?, message=? WHERE id=?
                    """, [now(), status, message, run_id])
                finally:
                    self.guard.release()

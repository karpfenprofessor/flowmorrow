"""Single background sync worker; no network calls inside database transactions."""

import hashlib
import os
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4

from flowmorrow.formatting import measurement_label
from flowmorrow.providers.ehyd import EhydClient, SERVICES, parse_csv
from flowmorrow.storage.database import now


class SyncManager:
    def __init__(self, database, client_factory=EhydClient):
        self.database = database
        self.client_factory = client_factory
        self.guard = Lock()

    @property
    def busy(self):
        return self.guard.locked()

    def start_discovery(self, automatic=False):
        return self._begin_discovery(background=True, automatic=automatic)

    def discover_now(self):
        return self._begin_discovery(background=False)

    def reload_stations(self, river, background=True):
        # Reject unsupported rivers before any destructive operation.
        if river != "gail":
            raise ValueError("Only the Gail catchment is currently supported")
        return self._begin_discovery(background=background, reset=True)

    def _begin_discovery(self, background, automatic=False, reset=False):
        if not self.guard.acquire(blocking=False):
            return False
        try:
            db = self.database
            if reset:
                db.reset_catchment()
            if automatic and (db.query("SELECT id FROM stations LIMIT 1")
                              or db.query("SELECT id FROM discovery_runs LIMIT 1")):
                self.guard.release()
                return False
            run_id = uuid4().hex
            db.execute("INSERT INTO discovery_runs VALUES (?, ?, NULL, 'running', ?)",
                       [run_id, now(), "Discovering Gail catchment stations…"])
            if reset:
                db.log_discovery(run_id, "Cleared previous data, CSVs, station selections and logs.")
            db.log_discovery(run_id, "Querying available stations in the Gail catchment area…")
            if background:
                Thread(target=self._discover, args=(run_id,), daemon=True).start()
        except BaseException:
            self.guard.release()
            raise
        if not background:
            self._discover(run_id)
        return True

    def _discover(self, run_id):
        db = self.database
        client = None
        try:
            client = self.client_factory()
            stations = client.discover()
            db.save_stations(stations)
            db.log_discovery(run_id, f"Found {len(stations)} stations in the catchment area.")
            errors = []
            for index, station in enumerate(stations, 1):
                label = (f"{station['name']} (HZB {station['id']}, "
                         f"{station.get('watercourse') or 'Unknown watercourse'})")
                db.log_discovery(
                    run_id, f"Checking measurements {index}/{len(stations)}: {label}")
                try:
                    products = client.series(station["id"])
                    db.save_series(station["id"], products)
                    measurements = "; ".join(measurement_label(product) for product in products)
                    db.log_discovery(
                        run_id, f"{label}: {len(products)} measurement series available"
                        + (f": {measurements}." if products else " (none offered)."))
                except Exception as exc:
                    errors.append(f"{station['name']}: {exc}")
                    db.log_discovery(run_id, f"Error checking {label}: {exc}")
            status = "partial" if errors else "success"
            message = (f"{len(stations)} stations discovered; new stations start unselected."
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

    def apply_selection(self, station_ids):
        if not self.guard.acquire(blocking=False):
            raise RuntimeError("Wait for the current discovery or sync to finish")
        try:
            return self.database.apply_selection(station_ids)
        finally:
            self.guard.release()

    def clear_data(self):
        if not self.guard.acquire(blocking=False):
            raise RuntimeError("Wait for the current discovery or sync to finish")
        try:
            self.database.clear_measurements()
        finally:
            self.guard.release()

    def start(self):
        if not self.guard.acquire(blocking=False):
            return False
        try:
            run_id = self.database.start_run()
            Thread(target=self._run, args=(run_id,), daemon=True).start()
        except BaseException:
            self.guard.release()
            raise
        return True

    def sync_now(self):
        """Synchronous entry point for diagnostics/tests, with the same guard."""
        if not self.guard.acquire(blocking=False):
            return False
        try:
            run_id = self.database.start_run()
        except BaseException:
            self.guard.release()
            raise
        self._run(run_id)
        return True

    def _run(self, run_id):
        db = self.database
        client = None
        failures = 0
        successes = 0
        try:
            stations = db.selected_stations()
            if stations:
                client = self.client_factory()
            for index, station in enumerate(stations, 1):
                sid = station["id"]
                db.execute("UPDATE sync_runs SET message=? WHERE id=?", [
                    f"Station {index}/{len(stations)}: {station['name']}", run_id])
                discovery_item = db.start_item(run_id, sid)
                db.execute("UPDATE sync_items SET url=? WHERE id=?", [
                    f"{SERVICES}/Messstellen/info?hzbnr={sid}", discovery_item])
                try:
                    series_list = client.series(sid)
                    db.save_series(sid, series_list)
                    db.finish_item(discovery_item, "success" if series_list else "unavailable")
                except Exception as exc:
                    failures += 1
                    db.finish_item(discovery_item, "failed", error=str(exc))
                    db.execute("UPDATE stations SET status='failed' WHERE id=?", [sid])
                    continue
                station_failed = False
                for series in series_list:
                    item_id = db.start_item(run_id, sid, series)
                    temporary = None
                    archive = None
                    imported = False
                    try:
                        body = client.download(series)
                        parsed = parse_csv(body, sid, series["unit"])
                        checksum = hashlib.sha256(body).hexdigest()
                        # Content-addressed staging: DB points to a durable file before
                        # commit. Delete previous archive only after a successful import.
                        old = db.query("SELECT archive_path FROM series WHERE id=?",
                                       [series["id"]])[0]["archive_path"]
                        archive = db.archives / f"{sid}-{series['parameter']}-{series['frequency']}-{checksum}.csv"
                        temporary = db.archives / f"{uuid4().hex}.tmp"
                        temporary.write_bytes(body)
                        os.replace(temporary, archive)
                        inserted, updated = db.import_values(series, parsed, run_id, archive, checksum)
                        imported = True
                        db.finish_item(item_id, "success", inserted=inserted, updated=updated,
                                       row_count=len(parsed.observations), checksum=checksum,
                                       archive_path=archive,
                                       first_day=min(day for day, _ in parsed.observations),
                                       last_day=max(day for day, _ in parsed.observations))
                        if old and old != str(archive):
                            Path(old).unlink(missing_ok=True)
                        successes += 1
                    except Exception as exc:
                        failures += 1
                        station_failed = True
                        db.finish_item(item_id, "failed", error=str(exc))
                    finally:
                        if temporary is not None:
                            temporary.unlink(missing_ok=True)
                        if archive is not None and not imported:
                            # Do not remove the previous successful snapshot when its
                            # checksum is identical to this failed import.
                            reference = db.query("SELECT archive_path FROM series WHERE id=?",
                                                 [series["id"]])[0]["archive_path"]
                            if reference != str(archive):
                                archive.unlink(missing_ok=True)
                has_q = any(s["parameter"] == "discharge" for s in series_list)
                status = "failed" if station_failed else ("synced" if has_q else "unavailable")
                db.execute("UPDATE stations SET status=? WHERE id=?", [status, sid])
            status = "partial" if failures else "success"
            message = f"{len(stations)} stations; {successes} series imported; {failures} failures."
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
                    db.execute("""
                        UPDATE sync_runs SET finished_at=?, status=?, message=? WHERE id=?
                    """, [now(), status, message, run_id])
                finally:
                    self.guard.release()

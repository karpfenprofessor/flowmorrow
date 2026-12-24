"""Single background sync worker; no network calls inside database transactions."""

import hashlib
import os
from pathlib import Path
import re
from threading import Lock, Thread
from uuid import uuid4

from flowmorrow.formatting import measurement_label
from flowmorrow.providers.catchment import CatchmentClient, catalogue_url, parse_measurements
from flowmorrow.providers.ehyd import EhydClient
from flowmorrow.storage.database import now
from flowmorrow.rivers import get_river


RAW_FILENAME = re.compile(
    r"(?:[0-9]+-[a-z_]+-(?:daily|monthly)-[0-9a-f]{64}\.csv"
    r"|geosphere-[0-9]+-weather-daily-[0-9a-f]{64}\.json)"
)


def prune_raw_files(directory, referenced_paths):
    """Remove obsolete generated downloads; call only when no file is being staged."""
    retained = {Path(path).resolve() for path in referenced_paths if path}
    removed = 0
    for path in directory.iterdir():
        if (RAW_FILENAME.fullmatch(path.name) and not path.is_symlink()
                and path.is_file() and path.resolve() not in retained):
            path.unlink()
            removed += 1
    return removed


class SyncManager:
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
        return self._begin_discovery(river, background=background, reset=True)

    def _begin_discovery(self, river, background, automatic=False, reset=False):
        config = get_river(river)
        if not self.guard.acquire(blocking=False):
            return False
        try:
            db = self.database
            if reset:
                db.reset_catchment(river)
            if automatic and (
                (self.catalog_version == 1 and db.query(
                    "SELECT station_id FROM river_stations WHERE river_id=? LIMIT 1", [river]))
                or db.query("SELECT id FROM discovery_runs WHERE river_id=? AND catalog_version>=? LIMIT 1",
                            [river, self.catalog_version])
            ):
                self.guard.release()
                return False
            run_id = uuid4().hex
            db.execute("""INSERT INTO discovery_runs
                       (id, started_at, finished_at, status, message, river_id, catalog_version)
                       VALUES (?, ?, NULL, 'running', ?, ?, ?)""",
                       [run_id, now(), f"Discovering {config.label} catchment stations…", river,
                        self.catalog_version])
            if reset:
                db.log_discovery(run_id, "Reset discovered memberships, selections and discovery logs; shared data retained.")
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
            stations = [s for s in stations
                        if not s.get("closed") and s.get("catalog_available", True)]
            db.log_discovery(run_id, f"Found {len(stations)} stations in the catchment area.")
            errors = list(getattr(client, "discovery_errors", []))
            for error in errors:
                db.log_discovery(run_id, error + "; previous memberships and selections retained.")
            for index, station in enumerate(stations, 1):
                label = (f"{station['name']} (GeoSphere {station['id'].split(':')[-1]})"
                         if station.get("kind") == "weather" else
                         f"{station['name']} (HZB {station['id']}, "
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

    def apply_selection(self, station_ids, river="gail", kind=None):
        get_river(river)
        if not self.guard.acquire(blocking=False):
            raise RuntimeError("Wait for the current discovery or sync to finish")
        try:
            return self.database.apply_selection(station_ids, river, kind=kind)
        finally:
            self.guard.release()

    def start(self, river="gail"):
        get_river(river)
        if not self.guard.acquire(blocking=False):
            return False
        try:
            run_id = self.database.start_run(river)
            Thread(target=self._run, args=(run_id, river), daemon=True).start()
        except BaseException:
            self.guard.release()
            raise
        return True

    def sync_now(self, river="gail"):
        """Synchronous entry point for diagnostics/tests, with the same guard."""
        get_river(river)
        if not self.guard.acquire(blocking=False):
            return False
        try:
            run_id = self.database.start_run(river)
        except BaseException:
            self.guard.release()
            raise
        self._run(run_id, river)
        return True

    def _run(self, run_id, river):
        db = self.database
        client = None
        failures = 0
        successes = 0
        try:
            stations = db.selected_stations(river)
            if stations:
                client = self.client_factory()
            for index, station in enumerate(stations, 1):
                sid = station["id"]
                db.execute("UPDATE sync_runs SET message=? WHERE id=?", [
                    f"Station {index}/{len(stations)}: {station['name']}", run_id])
                discovery_item = db.start_item(run_id, sid)
                db.execute("UPDATE sync_items SET url=? WHERE id=?", [
                    catalogue_url(sid), discovery_item])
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
                        parsed = parse_measurements(body, series)
                        checksum = hashlib.sha256(body).hexdigest()
                        # Content-addressed staging: DB points to a durable file before
                        # commit. Delete previous archive only after a successful import.
                        old = db.query("SELECT archive_path FROM series WHERE id=?",
                                       [series["id"]])[0]["archive_path"]
                        safe_sid = sid.replace(":", "-")
                        extension = "json" if sid.startswith("geosphere:") else "csv"
                        archive_parameter = "weather" if extension == "json" else series["parameter"]
                        archive = db.archives / f"{safe_sid}-{archive_parameter}-{series['frequency']}-{checksum}.{extension}"
                        temporary = db.archives / f"{uuid4().hex}.tmp"
                        temporary.write_bytes(body)
                        os.replace(temporary, archive)
                        inserted, updated = db.import_values(series, parsed, run_id, archive, checksum)
                        imported = True
                        usable = any(value is not None for _, value in parsed.observations)
                        db.finish_item(item_id, "success" if usable else "unavailable",
                                       inserted=inserted, updated=updated,
                                       row_count=len(parsed.observations), checksum=checksum,
                                       archive_path=archive,
                                       first_day=min(day for day, _ in parsed.observations),
                                       last_day=max(day for day, _ in parsed.observations))
                        if old and old != str(archive) and not db.query(
                            "SELECT 1 FROM series WHERE archive_path=? LIMIT 1", [old]
                        ):
                            Path(old).unlink(missing_ok=True)
                        successes += int(usable)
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
                            references = db.query(
                                "SELECT 1 FROM series WHERE archive_path=? LIMIT 1", [str(archive)])
                            if not references:
                                archive.unlink(missing_ok=True)
                has_data = bool(db.query("""
                    SELECT 1 FROM observations o JOIN series s ON s.id=o.series_id
                    WHERE s.station_id=? AND o.value IS NOT NULL
                    AND (? OR s.parameter='discharge') LIMIT 1
                """, [sid, station.get("kind") == "weather"]))
                status = "failed" if station_failed else ("synced" if has_data else "unavailable")
                db.execute("UPDATE stations SET status=? WHERE id=?", [status, sid])
            # Include all rivers, deselected stations and unavailable series: a raw
            # file is obsolete only when no current series still references it.
            # Historical sync_items are logs, not retained-file references.
            with db.lock:
                prune_raw_files(db.archives, [
                    row["archive_path"] for row in db.query(
                        "SELECT archive_path FROM series WHERE archive_path IS NOT NULL")
                ])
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

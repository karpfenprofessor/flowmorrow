"""Background hourly weather downloads with per-chunk atomic publication."""

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import os
from threading import RLock, Thread
from uuid import uuid4

from flowmorrow.providers.hourly_weather import HourlyWeatherClient
from flowmorrow.rivers import get_river


class HourlyWeatherDownloader:
    def __init__(self, database, guard, client_factory=HourlyWeatherClient):
        self.database = database
        self.guard = guard
        self.client_factory = client_factory
        self.lock = RLock()
        self._state = None

    def state(self):
        with self.lock:
            return dict(self._state) if self._state else None

    def _log(self, message):
        with self.lock:
            self._state["log"] += message + "\n"

    def start(self, river, start, end, background=True):
        get_river(river)
        first = datetime.combine(date.fromisoformat(start), time.min, timezone.utc)
        last = datetime.combine(date.fromisoformat(end), time.min, timezone.utc) + timedelta(hours=23)
        if first > last:
            raise ValueError("Start date must not follow end date")
        if not self.guard.acquire(blocking=False):
            return False
        try:
            stations = [s for s in self.database.hourly_stations(river)
                        if s["kind"] == "weather" and s["sync_enabled"]
                        and not s["closed"] and s["catalog_available"]]
            with self.lock:
                self._state = {"id": uuid4().hex, "river": river, "busy": True, "log": ""}
            args = (stations, first, last)
            if background:
                Thread(target=self._run, args=args, daemon=True).start()
            else:
                self._run(*args)
        except BaseException:
            with self.lock:
                if self._state:
                    self._state["busy"] = False
            self.guard.release()
            raise
        return True

    def _run(self, stations, first, last):
        client = None
        try:
            if not stations:
                self._log("Select hourly weather stations in this catchment first.")
                return
            client = self.client_factory()
            for station in stations:
                sid = station["id"]
                self._log(f"{station['name']}: downloading {first.date()} to {last.date()} (UTC).")
                count = 0
                try:
                    for chunk in client.chunks(sid, first, last):
                        self._publish(chunk)
                        count += 1
                        self._log(f"{sid}: stored {chunk['start'].isoformat()} to "
                                  f"{chunk['end'].isoformat()}; "
                                  f"{sum(len(v) for v in chunk['values'].values()):,} readings.")
                    self._log(f"{sid}: completed {count} chunk(s).")
                except Exception as exc:
                    self._log(f"{sid}: failed after {count} committed chunk(s); "
                              f"previous readings retained for the failed chunk. {exc}")
        except Exception as exc:
            self._log(f"Hourly weather download failed: {exc}")
        finally:
            try:
                if client is not None:
                    try:
                        client.close()
                    except Exception as exc:
                        self._log(f"Could not close GeoSphere client: {exc}")
            finally:
                with self.lock:
                    self._state["busy"] = False
                self.guard.release()

    def _publish(self, chunk):
        directory = self.database.directory / "hourly" / "weather" / "raw"
        directory.mkdir(parents=True, exist_ok=True)
        checksum = hashlib.sha256(chunk["body"]).hexdigest()
        archive = directory / f"{checksum}.json"
        temporary = directory / f"{uuid4().hex}.tmp"
        created = not archive.exists()
        try:
            temporary.write_bytes(chunk["body"])
            os.replace(temporary, archive)
            self.database.import_hourly_weather(chunk, archive, checksum)
        finally:
            temporary.unlink(missing_ok=True)
            if created and not self.database.query(
                "SELECT 1 FROM hourly_weather_chunks WHERE archive_path=? LIMIT 1", [str(archive)]
            ):
                archive.unlink(missing_ok=True)
        # Only prune our own generated archives, after successful publication.
        references = {row["archive_path"] for row in self.database.query(
            "SELECT archive_path FROM hourly_weather_chunks")}
        for path in directory.glob("*.json"):
            if (len(path.stem) == 64 and all(c in "0123456789abcdef" for c in path.stem)
                    and not path.is_symlink() and str(path) not in references):
                path.unlink()

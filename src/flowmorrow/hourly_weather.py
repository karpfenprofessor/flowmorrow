"""Background hourly weather downloads with per-chunk atomic publication."""

from datetime import datetime, timezone
from threading import RLock, Thread
from uuid import uuid4

from flowmorrow.providers.hourly_weather import HourlyWeatherClient
from flowmorrow.rivers import get_river


EARLIEST_HOUR = datetime(1981, 1, 1, tzinfo=timezone.utc)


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

    def start(self, river, background=True):
        get_river(river)
        if not self.guard.acquire(blocking=False):
            return False
        try:
            first = EARLIEST_HOUR
            last = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            stations = [s for s in self.database.hourly_stations(river)
                         if s["kind"] == "weather"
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
                self._log("No available hourly weather stations in this catchment.")
                return
            client = self.client_factory()
            for station in stations:
                sid = station["id"]
                self._log(f"{station['name']}: checking {first.isoformat()} to "
                          f"{last.isoformat()} (UTC).")
                count = 0
                try:
                    available_first, available_last, parameters = client.coverage(sid, first, last)
                    self._log(f"{sid}: available coverage {available_first.isoformat()} to "
                              f"{available_last.isoformat()} (UTC).")
                    requests = {}
                    for code in parameters:
                        for gap in self.database.missing_hourly_weather_ranges(
                            sid, code, available_first, available_last
                        ):
                            window = (gap["first_hour"].replace(tzinfo=timezone.utc),
                                      gap["last_hour"].replace(tzinfo=timezone.utc))
                            requests.setdefault(window, []).append(code)
                    if not requests:
                        self._log(f"{sid}: up to date; no missing hours in available coverage.")
                    for (start, end), codes in sorted(requests.items()):
                        self._log(f"{sid}: requesting gap {start.isoformat()} to "
                                  f"{end.isoformat()} ({', '.join(codes)}; UTC).")
                        for chunk in client.chunks(sid, start, end, codes=codes):
                            if not any(len(values) for values in chunk["values"].values()):
                                self._log(f"{sid}: empty response for "
                                          f"{chunk['start'].isoformat()} to "
                                          f"{chunk['end'].isoformat()} "
                                          f"({', '.join(codes)}; UTC); "
                                          "left eligible for retry; continuing.")
                                continue
                            self._publish(chunk)
                            count += 1
                            self._log(f"{sid}: stored {chunk['start'].isoformat()} to "
                                      f"{chunk['end'].isoformat()} ({', '.join(codes)}); "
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
        self.database.import_hourly_weather(chunk)

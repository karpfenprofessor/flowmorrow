"""Offline contract, storage, sync and figure regression tests."""

from datetime import date
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from flowmorrow.providers.ehyd import (
    EhydClient, basin_geometry, parse_csv, regular_observations,
)
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from flowmorrow.app.views import chart


def csv_body(station="1", unit="m³/s", rows=None):
    rows = rows or ["01.01.2023 00:00:00;1,5", "02.01.2023 00:00:00;Lücke",
                    "31.12.2023 00:00:00;2,5", "01.01.2024 00:00:00;Lücke"]
    return (f"Messstelle: ;Example\nHZB-Nummer: ;{station}\nEinheit: ;[{unit}]\n"
            "Werte:\n" + "\n".join(rows)).encode("cp1252")


def station(sid="1"):
    return dict(id=sid, name=f"Station {sid}", watercourse="Tributary",
                lon=13.0, lat=46.6, closed=False, basin_id="901870010", metadata={})


def series(sid="1"):
    return dict(id=f"{sid}:Q-Tagesmittel", station_id=sid, parameter="discharge",
                frequency="daily", unit="m³/s", url="https://example.test/download",
                filename=f"Q-Tagesmittel-{sid}.csv")


class CSVTests(unittest.TestCase):
    def test_legacy_encoding_decimal_comma_gap_and_boundary(self):
        parsed = parse_csv(csv_body(), "1", "m³/s")
        self.assertEqual(parsed.observations[0], (date(2023, 1, 1), 1.5))
        self.assertIsNone(parsed.observations[1][1])
        self.assertIsNone(parsed.observations[-1][1])

    def test_utf8_and_negative_temperature(self):
        body = csv_body(unit="°C", rows=["01.01.2023 00:00:00;-2,5"])
        body = body.decode("cp1252").encode("utf-8-sig")
        self.assertEqual(parse_csv(body, "1", "°C").observations[0][1], -2.5)

    def test_invalid_files_rejected_before_import(self):
        for body in (
            b"<html>not a CSV</html>", b"error", csv_body(station="2"),
            csv_body(unit="cm"), csv_body(rows=["bad;1"]),
            csv_body(rows=["01.01.2023 00:00:00;NaN"]),
            csv_body(rows=["01.01.2023 00:00:00;Lücke"]),
            csv_body(rows=["01.01.2023 00:00:00;1", "01.01.2023 01:00:00;2"]),
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                parse_csv(body, "1", "m³/s")

    def test_omitted_daily_and_monthly_dates_are_gaps(self):
        rows = regular_observations([(date(2023, 1, 1), 1),
                                     (date(2023, 1, 3), 2)], "daily")
        self.assertEqual(rows[1], (date(2023, 1, 2), None))
        rows = regular_observations([(date(2023, 1, 1), 1),
                                     (date(2023, 3, 1), 2)], "monthly")
        self.assertEqual(rows[1], (date(2023, 2, 1), None))

    def test_nested_catalogue_and_variable_file_numbers(self):
        client = EhydClient()
        self.addCleanup(client.close)
        response = Mock()
        response.json.return_value = [{"data": [{"tag": "dl_mstfiles", "data": {
            "fileData": [
                {"fileName": "Q-Tagesmittel-1.csv", "fileNr": 12},
                {"fileName": "Q-Monatsmaxima-1.csv", "fileNr": 4},
                {"fileName": "WT-Monatsmittel-1.csv", "fileNr": 7},
            ]}}]}]
        with patch.object(client, "get", return_value=response):
            result = client.series("1")
        self.assertEqual(len(result), 2)
        self.assertTrue(result[0]["url"].endswith("file=12"))
        self.assertEqual(result[1]["frequency"], "monthly")

    def test_html_or_non_attachment_download_rejected(self):
        client = EhydClient()
        self.addCleanup(client.close)
        response = Mock(headers={"content-type": "text/html"})
        with patch.object(client, "get", return_value=response), self.assertRaises(ValueError):
            client.download(series())

    def test_basin_axis_order_and_holes(self):
        body = b"""<root xmlns:gml="http://www.opengis.net/gml/3.2">
        <gml:PolygonPatch><gml:exterior><gml:LinearRing><gml:posList>
        46 12 46 14 48 14 48 12 46 12
        </gml:posList></gml:LinearRing></gml:exterior>
        <gml:interior><gml:LinearRing><gml:posList>
        46.5 12.5 46.5 13 47 13 47 12.5 46.5 12.5
        </gml:posList></gml:LinearRing></gml:interior>
        </gml:PolygonPatch></root>"""
        from shapely.geometry import Point
        geometry = basin_geometry(body)
        self.assertTrue(geometry.covers(Point(13.5, 47.5)))
        self.assertFalse(geometry.covers(Point(12.7, 46.7)))


class FakeClient:
    def __init__(self):
        self.body = csv_body()
        self.fail = False

    def discover(self, river="gail"):
        return [station(), station("2")]

    def series(self, sid):
        return [series(sid)] if sid == "1" else []

    def download(self, descriptor):
        if self.fail:
            raise ValueError("CSV not downloadable")
        return self.body

    def close(self):
        pass


class StorageSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.client = FakeClient()
        self.manager = SyncManager(self.db, lambda: self.client)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db.close)
        self.manager.discover_now()
        self.manager.apply_selection(["1", "2"])

    def test_sync_persistence_latest_range_and_unavailable_station(self):
        self.manager.sync_now()
        self.assertEqual(self.db.default_range(), ("2023-01-01", "2023-12-31"))
        stations = self.db.stations()
        self.assertEqual(len(stations), 2)
        self.assertEqual(stations[1]["status"], "unavailable")
        self.assertEqual(stations[0]["last_discharge"], date(2023, 12, 31))
        self.assertEqual(self.db.query("SELECT status FROM sync_runs")[0]["status"], "success")
        self.assertEqual(len(list(self.db.archives.glob("*.csv"))), 1)
        self.db.close()
        self.db = Database(self.temp.name)
        # Cleanup registered above holds the old bound method; close the reopened DB.
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.default_range()[1], "2023-12-31")

    def test_idempotent_resync_corrections_and_latest_archive_only(self):
        self.manager.sync_now()
        self.manager.sync_now()
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
        self.assertEqual(len(list(self.db.archives.glob("*.csv"))), 1)
        self.client.body = csv_body(rows=[
            "01.01.2023 00:00:00;4,5", "02.01.2023 00:00:00;6,5",
            "03.01.2023 00:00:00;9,5",
        ])
        self.manager.sync_now()
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 5)
        self.assertEqual(self.db.query("SELECT value FROM observations ORDER BY day")[0]["value"], 4.5)
        item = self.db.query("""
            SELECT inserted, updated FROM sync_items WHERE series_id IS NOT NULL
            ORDER BY started_at DESC LIMIT 1
        """)[0]
        self.assertEqual(item, {"inserted": 1, "updated": 2})
        self.assertEqual(len(list(self.db.archives.glob("*.csv"))), 1)
        self.assertEqual(len(self.db.query("SELECT * FROM sync_runs")), 3)
        self.assertEqual(self.db.default_range()[1], "2023-12-31")
        self.assertEqual(self.db.query(
            "SELECT value FROM observations WHERE day='2023-12-31'"), [{"value": 2.5}])
        self.manager.sync_now()
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 5)
        self.assertEqual(self.db.query("""
            SELECT inserted, updated FROM sync_items WHERE series_id IS NOT NULL
            ORDER BY started_at DESC LIMIT 1
        """)[0], {"inserted": 0, "updated": 0})

    def test_explicit_gap_corrections_update_values_but_absent_dates_are_retained(self):
        self.manager.sync_now()
        original = self.db.query(
            "SELECT * FROM observations WHERE day='2023-12-31'")[0]
        self.client.body = csv_body(rows=[
            "01.01.2023 00:00:00;Lücke", "02.01.2023 00:00:00;6,5",
        ])
        self.manager.sync_now()
        self.assertEqual(self.db.query(
            "SELECT value FROM observations WHERE day='2023-01-01'"), [{"value": None}])
        self.assertEqual(self.db.query(
            "SELECT value FROM observations WHERE day='2023-01-02'"), [{"value": 6.5}])
        self.assertEqual(self.db.query(
            "SELECT * FROM observations WHERE day='2023-12-31'")[0], original)
        self.assertEqual(self.db.query("""
            SELECT inserted, updated FROM sync_items WHERE series_id IS NOT NULL
            ORDER BY started_at DESC LIMIT 1
        """)[0], {"inserted": 0, "updated": 2})

    def test_failures_preserve_values_archive_and_other_stations(self):
        self.manager.sync_now()
        original = list(self.db.archives.glob("*.csv"))[0].read_bytes()
        self.client.fail = True
        self.manager.sync_now()
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
        self.assertEqual(list(self.db.archives.glob("*.csv"))[0].read_bytes(), original)
        self.assertEqual(self.db.stations()[0]["status"], "failed")
        self.assertEqual(self.db.stations()[1]["status"], "unavailable")
        self.assertEqual(self.db.query("""
            SELECT status FROM sync_runs ORDER BY started_at DESC LIMIT 1
        """)[0]["status"], "partial")

    def test_malformed_csv_preserves_existing_snapshot(self):
        self.manager.sync_now()
        self.client.body = b"<html>error</html>"
        self.manager.sync_now()
        self.assertEqual(self.db.default_range()[1], "2023-12-31")
        self.assertEqual(len(list(self.db.archives.glob("*.csv"))), 1)

    def test_transaction_rolls_back_on_invalid_import(self):
        self.manager.sync_now()
        parsed = parse_csv(csv_body(), "1", "m³/s")
        with patch.object(self.db, "connection", wraps=self.db.connection) as con:
            def execute(sql, params=None):
                if "INSERT INTO observations" in sql:
                    raise ValueError("simulated write error")
                return self.db_connection.execute(sql, params or [])
            self.db_connection = self.db.connection._mock_wraps
            con.execute.side_effect = execute
            with self.assertRaises(ValueError):
                self.db.import_values(series(), parsed, "test", "x", "hash")
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)

    def test_removed_membership_does_not_withdraw_shared_station_data(self):
        self.manager.sync_now()
        self.db.save_stations([station("2")])
        self.assertEqual([s["id"] for s in self.db.stations()], ["2"])
        self.assertEqual(self.db.query("SELECT status FROM stations WHERE id='1'")[0]["status"], "synced")
        self.assertTrue(self.db.query("SELECT available FROM series")[0]["available"])
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)

    def test_selector_parameter_date_filter_and_chart_gap(self):
        self.manager.sync_now()
        self.assertEqual(self.db.chart_series([], "discharge", "2023-01-01", "2023-12-31"), [])
        rows = self.db.chart_series(["1"], "discharge", "2023-01-01", "2023-01-02")
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.db.chart_series(["1"], "water_temperature", "2023-01-01", "2023-12-31"), [])
        figure = chart(rows, "discharge", "2023-01-01", "2023-01-02")
        self.assertFalse(figure.data[0].connectgaps)
        self.assertIsNone(figure.data[0].y[1])

    def test_overlapping_sync_prevented(self):
        entered, release = Event(), Event()
        original = self.client.download
        def wait_download(descriptor):
            entered.set()
            release.wait(10)
            return original(descriptor)
        self.client.download = wait_download
        self.assertTrue(self.manager.start())
        self.assertTrue(entered.wait(5))
        self.assertFalse(self.manager.start())
        self.assertFalse(self.manager.start_discovery())
        self.assertFalse(self.manager.reload_stations("gail"))
        with self.assertRaises(RuntimeError):
            self.manager.apply_selection([])
        release.set()
        # Acquiring the guard waits for worker completion without polling.
        self.assertTrue(self.manager.guard.acquire(timeout=10))
        self.manager.guard.release()

    def test_discovery_failure_recorded(self):
        self.client.discover = Mock(side_effect=RuntimeError("Network unavailable"))
        self.manager.discover_now()
        self.assertEqual(self.db.query("""
            SELECT status FROM discovery_runs ORDER BY started_at DESC LIMIT 1
        """)[0]["status"], "failed")

    def test_restart_marks_unfinished_runs_interrupted(self):
        self.db.start_run()
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.query("SELECT status FROM sync_runs")[0]["status"], "interrupted")

    def test_deselection_preserves_measurements_csv_and_history(self):
        self.manager.sync_now()
        self.manager.apply_selection(["2"])
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
        self.assertEqual(len(list(self.db.archives.iterdir())), 1)
        self.assertEqual(self.db.enabled_ids(), ["2"])
        self.assertEqual(len(self.db.query("SELECT * FROM sync_runs")), 1)
        self.assertEqual(len(self.db.stations()), 2)
        self.assertIsNotNone(self.db.query("SELECT archive_path FROM series")[0]["archive_path"])
        self.manager.apply_selection(["1", "2"])
        self.manager.sync_now()
        self.assertEqual(self.db.default_range()[1], "2023-12-31")

    def test_failed_reset_restores_csvs_database_and_selection(self):
        self.manager.sync_now()
        original_files = sorted(p.name for p in self.db.archives.iterdir())
        connection = self.db.connection
        with patch.object(self.db, "connection", wraps=connection) as con:
            def execute(sql, params=None):
                if "DELETE FROM river_stations" in sql:
                    raise ValueError("simulated database failure")
                return connection.execute(sql, params or [])
            con.execute.side_effect = execute
            with self.assertRaises(ValueError):
                self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.enabled_ids(), ["1", "2"])
        self.assertEqual(sorted(p.name for p in self.db.archives.iterdir()), original_files)
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)

    def test_reload_resets_memberships_and_selections_but_retains_shared_records(self):
        self.manager.sync_now()
        self.db.save_stations([station("9")])
        def discover(river):
            self.assertEqual(river, "gail")
            self.assertEqual(self.db.stations(), [])
            self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
            self.assertEqual(len(list(self.db.archives.iterdir())), 1)
            self.assertEqual(len(self.db.query("SELECT * FROM discovery_runs")), 1)
            return [station(), station("3")]
        self.client.discover = Mock(side_effect=discover)
        self.assertTrue(self.manager.reload_stations("gail", background=False))
        self.assertEqual({s["id"] for s in self.db.stations()}, {"1", "3"})
        self.assertEqual(self.db.enabled_ids(), [])
        self.assertEqual(self.db.default_range()[1], "2023-12-31")
        self.assertEqual(self.db.query("SELECT status FROM discovery_runs")[0]["status"], "success")

    def test_reload_failure_retains_shared_records_without_restoring_memberships(self):
        self.manager.sync_now()
        self.client.discover = Mock(side_effect=RuntimeError("Offline"))
        self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.stations(), [])
        self.assertEqual(len(self.db.query("SELECT * FROM sync_runs")), 1)
        self.assertEqual(len(list(self.db.archives.iterdir())), 1)
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)
        self.assertEqual(self.db.query("SELECT status FROM discovery_runs")[0]["status"], "failed")
        messages = [row["message"] for row in self.db.query(
            "SELECT message FROM discovery_events ORDER BY created_at, rowid")]
        self.assertIn("shared data retained", messages[0])
        self.assertIn("Querying available stations", messages[1])
        self.assertEqual(messages[-1], "Discovery failed: Offline")

    def test_discovery_log_retains_progress_and_catalogue_errors(self):
        self.client.series = Mock(side_effect=RuntimeError("Catalogue offline"))
        self.manager.reload_stations("gail", background=False)
        messages = [row["message"] for row in self.db.query(
            "SELECT message FROM discovery_events ORDER BY created_at, rowid")]
        self.assertTrue(any("Found 2 stations" in message for message in messages))
        self.assertTrue(any("Checking measurements 1/2" in message for message in messages))
        self.assertTrue(any("Checking measurements 2/2" in message for message in messages))
        self.assertTrue(any("Error checking" in message and "Catalogue offline" in message
                            for message in messages))
        self.assertIn("Discovery partial", messages[-1])
        run_id = self.db.query("SELECT id FROM discovery_runs")[0]["id"]
        self.client.series = FakeClient().series
        self.manager.reload_stations("gail", background=False)
        self.assertEqual(self.db.query(
            "SELECT * FROM discovery_events WHERE run_id=?", [run_id]), [])
        self.assertTrue(self.db.query("SELECT * FROM discovery_events"))

    def test_discovery_log_includes_station_context_and_measurements(self):
        messages = "\n".join(row["message"] for row in self.db.query(
            "SELECT message FROM discovery_events ORDER BY created_at, rowid"))
        self.assertIn("Found 2 stations", messages)
        self.assertIn("Station 1 (HZB 1, Tributary)", messages)
        self.assertIn("1 measurement series available: Discharge (daily, m³/s)", messages)
        self.assertIn("Station 2 (HZB 2, Tributary)", messages)
        self.assertIn("0 measurement series available (none offered)", messages)

    def test_download_date_range_is_kept_per_item_including_gap_dates(self):
        self.manager.sync_now()
        original = self.db.query("SELECT * FROM sync_items WHERE series_id IS NOT NULL")[0]
        self.assertEqual(original["first_day"], date(2023, 1, 1))
        self.assertEqual(original["last_day"], date(2024, 1, 1))
        self.client.body = csv_body(rows=["01.06.2024 00:00:00;3"])
        self.manager.sync_now()
        saved = self.db.query("SELECT * FROM sync_items WHERE id=?", [original["id"]])[0]
        self.assertEqual(saved["first_day"], original["first_day"])
        self.assertEqual(saved["last_day"], original["last_day"])
        latest = self.db.query("""
            SELECT * FROM sync_items WHERE series_id IS NOT NULL ORDER BY started_at DESC LIMIT 1
        """)[0]
        self.assertEqual(latest["first_day"], date(2024, 6, 1))
        self.assertEqual(latest["last_day"], date(2024, 6, 1))

    def test_existing_sync_items_get_nullable_date_columns_without_losing_logs(self):
        self.manager.sync_now()
        original = self.db.query("SELECT * FROM sync_items")
        self.db.execute("ALTER TABLE sync_items DROP COLUMN first_day")
        self.db.execute("ALTER TABLE sync_items DROP COLUMN last_day")
        self.db.close()
        self.db = Database(self.temp.name)
        self.addCleanup(self.db.close)
        migrated = self.db.query("SELECT * FROM sync_items")
        self.assertEqual(len(migrated), len(original))
        for item in migrated:
            old = next(row for row in original if row["id"] == item["id"])
            self.assertEqual(item, dict(old, first_day=None, last_day=None))

    def test_reload_rejects_unsupported_river_without_deleting_data(self):
        self.manager.sync_now()
        with self.assertRaises(ValueError):
            self.manager.reload_stations("other", background=False)
        self.assertEqual(self.db.query("SELECT count(*) n FROM observations")[0]["n"], 4)

    def test_sync_preserves_unrelated_csv_files(self):
        self.manager.sync_now()
        unrelated = self.db.archives / "personal-notes.csv"
        unrelated.write_text("Do not remove")
        self.client.body = csv_body(rows=["01.06.2024 00:00:00;3"])
        self.manager.sync_now()
        self.assertEqual(unrelated.read_text(), "Do not remove")
        self.assertEqual(len(list(self.db.archives.iterdir())), 2)

    def test_sync_prunes_only_obsolete_generated_raw_files(self):
        self.manager.sync_now()
        current = next(self.db.archives.glob("*.csv"))
        csv_orphan = self.db.archives / f"987-discharge-daily-{'a' * 64}.csv"
        json_orphan = self.db.archives / f"geosphere-987-weather-daily-{'b' * 64}.json"
        for path in (csv_orphan, json_orphan):
            path.write_text("obsolete")
        # A file named in historical logs alone does not need to be retained.
        self.db.execute("UPDATE sync_items SET archive_path=? WHERE series_id IS NOT NULL",
                        [str(csv_orphan)])
        unrelated = self.db.archives / "personal-notes.csv"
        unrelated.write_text("keep")
        nested = self.db.archives / f"999-discharge-daily-{'c' * 64}.csv"
        nested.mkdir()
        (nested / "notes.txt").write_text("keep nested files")
        self.manager.sync_now()
        self.assertTrue(current.exists())
        self.assertFalse(csv_orphan.exists())
        self.assertFalse(json_orphan.exists())
        self.assertEqual(unrelated.read_text(), "keep")
        self.assertTrue((nested / "notes.txt").exists())
        self.assertEqual(len(self.db.query("SELECT * FROM sync_runs")), 2)
        self.assertTrue(self.db.query("SELECT * FROM sync_items WHERE archive_path=?",
                                      [str(csv_orphan)]))

    def test_failed_sync_keeps_current_file_but_cleans_obsolete_files(self):
        self.manager.sync_now()
        current = next(self.db.archives.glob("*.csv"))
        original = current.read_bytes()
        orphan = self.db.archives / f"987-water_level-daily-{'d' * 64}.csv"
        orphan.write_text("obsolete")
        self.client.fail = True
        self.manager.sync_now()
        self.assertEqual(current.read_bytes(), original)
        self.assertFalse(orphan.exists())
        self.assertEqual(self.db.query(
            "SELECT status FROM sync_runs ORDER BY started_at DESC LIMIT 1")[0]["status"],
            "partial")

    def test_cleanup_keeps_other_river_and_deselected_series_files(self):
        self.manager.sync_now()
        first = next(self.db.archives.glob("*.csv"))
        self.db.save_stations([station("3")], "isel")
        self.db.save_series("3", [series("3")])
        other = self.db.archives / f"3-discharge-daily-{'e' * 64}.csv"
        other.write_text("other river")
        self.db.execute("UPDATE series SET archive_path=?, available=false WHERE station_id='3'",
                        [str(other)])
        # No selected stations means no downloads, but orphan cleanup still runs.
        self.manager.apply_selection([])
        orphan = self.db.archives / f"987-discharge-daily-{'f' * 64}.csv"
        orphan.write_text("obsolete")
        self.manager.sync_now()
        self.assertTrue(first.exists())
        self.assertTrue(other.exists())
        self.assertFalse(orphan.exists())

    def test_measurement_sync_never_discovers_stations(self):
        self.client.discover = Mock(side_effect=AssertionError("Must not discover during sync"))
        self.manager.sync_now()
        self.client.discover.assert_not_called()
        self.assertEqual(self.db.query("SELECT status FROM sync_runs")[0]["status"], "success")

    def test_refresh_preserves_selections_and_new_stations_start_unselected(self):
        self.client.discover = Mock(return_value=[station(), station("2"), station("3")])
        self.manager.discover_now()
        self.assertEqual(self.db.enabled_ids(), ["1", "2"])
        self.assertFalse(next(s for s in self.db.stations() if s["id"] == "3")["sync_enabled"])
        self.assertFalse(self.manager.start_discovery(automatic=True))


class FirstDiscoveryTests(unittest.TestCase):
    def test_discovery_only_populates_catalogue_with_all_stations_unselected(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            self.addCleanup(db.close)
            client = FakeClient()
            client.download = Mock(side_effect=AssertionError("Discovery must not download CSVs"))
            manager = SyncManager(db, lambda: client)
            manager.discover_now()
            self.assertEqual(db.enabled_ids(), [])
            self.assertEqual(len(db.stations()), 2)
            self.assertEqual(db.query("SELECT count(*) n FROM observations")[0]["n"], 0)
            self.assertEqual(len(db.query("SELECT * FROM series")), 1)
            self.assertEqual(list(db.archives.iterdir()), [])
            manager.sync_now()
            client.download.assert_not_called()
            self.assertEqual(db.query("SELECT status FROM sync_runs")[0]["status"], "success")
            db.close()

    def test_failed_first_discovery_requires_explicit_retry(self):
        with TemporaryDirectory() as directory:
            db = Database(directory)
            client = FakeClient()
            client.discover = Mock(side_effect=RuntimeError("Offline"))
            manager = SyncManager(db, lambda: client)
            try:
                self.assertTrue(manager.start_discovery(automatic=True))
                self.assertTrue(manager.guard.acquire(timeout=10))
                manager.guard.release()
                self.assertFalse(manager.start_discovery(automatic=True))
                self.assertEqual(client.discover.call_count, 1)
                self.assertTrue(manager.discover_now())
                self.assertEqual(client.discover.call_count, 2)
            finally:
                db.close()

    def test_migration_adds_unselected_flag_without_dropping_existing_metadata(self):
        import duckdb
        from pathlib import Path
        with TemporaryDirectory() as directory:
            con = duckdb.connect(str(Path(directory) / "flowmorrow.duckdb"))
            con.execute("""CREATE TABLE stations (
                id VARCHAR PRIMARY KEY, name VARCHAR, watercourse VARCHAR,
                lon DOUBLE, lat DOUBLE, closed BOOLEAN, basin_id VARCHAR,
                metadata VARCHAR, discovered_at VARCHAR, status VARCHAR
            )""")
            con.execute("INSERT INTO stations VALUES ('1','Old station','Gail',13,46,false,'x','{}','x','synced')")
            con.close()
            db = Database(directory)
            try:
                self.assertEqual(db.enabled_ids(), [])
                self.assertEqual(db.stations()[0]["name"], "Old station")
                db.save_stations([station()])
                self.assertEqual(db.enabled_ids(), [])
            finally:
                db.close()

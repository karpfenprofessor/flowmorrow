"""Offline app layout and callback-graph contracts."""

from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from dash import no_update

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database
from flowmorrow.sync import DiscoveryManager
from helpers import callback, find


class AppLayoutTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(directory.name)
        self.addCleanup(self.db.close)
        self.manager = DiscoveryManager(self.db)
        self.app = create_app(self.db, self.manager)

    def test_historical_navigation_has_catchment_and_chart_viewer(self):
        tabs = find(self.app.layout, "historical-tabs")
        self.assertEqual([(t.label, t.value) for t in tabs.children],
                         [("Catchment Area", "catchment-area"), ("Chart Viewer", "chart-viewer")])
        for retired in ("sync-button", "sync-stations-table", "hourly-water-stations-table",
                        "hourly-import-result", "hourly-weather-result", "discharge-chart"):
            self.assertIsNone(find(self.app.layout, retired))
        self.assertEqual(len(find(self.app.layout, "model-tabs").children), 3)
        self.assertIsNotNone(find(self.app.layout, "forecast-sync"))

    def test_app_serves_layout_and_every_callback_dependency_exists(self):
        client = self.app.server.test_client()
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/_dash-layout").status_code, 200)
        self.assertEqual(client.get("/_dash-dependencies").status_code, 200)
        for entry in self.app.callback_map.values():
            outputs = entry["output"]
            if not isinstance(outputs, list):
                outputs = [outputs]
            for output in outputs:
                # Dash assigns an internal output ID to no-output callbacks.
                if not entry.get("no_output"):
                    self.assertIsNotNone(find(self.app.layout, output.component_id),
                                         output.component_id)
            for dependency in entry["inputs"] + entry["state"]:
                if dependency["id"].startswith("{"):
                    self.assertEqual(json.loads(dependency["id"]), {
                        "type": "preparation-series", "river": ["ALL"],
                        "target": ["ALL"], "series": ["ALL"],
                    })
                    continue
                self.assertIsNotNone(find(self.app.layout, dependency["id"]), dependency["id"])

    def test_model_has_no_frequency_switch_or_frequency_column(self):
        self.assertIsNone(find(self.app.layout, "model-frequency-toggle"))
        from flowmorrow.app.preparation import layout
        columns = find(layout(), "preparation-measurements").columns
        self.assertNotIn("frequency", [column["id"] for column in columns])
        self.assertFalse(any("historical-tabs.value" in key for key in self.app.callback_map))

    def test_preparation_and_training_are_active_evaluation_remains_dormant(self):
        self.assertIsNotNone(find(self.app.layout, "preparation-start"))
        self.assertTrue(hasattr(self.app, "flowmorrow_preparation"))
        self.assertIsNotNone(find(self.app.layout, "training-start"))
        self.assertTrue(hasattr(self.app, "flowmorrow_training"))
        for name in ("evaluation",):
            self.assertIsNotNone(find(self.app.layout, f"model-{name}-placeholder"))
            self.assertFalse(hasattr(self.app, f"flowmorrow_{name}"))
            self.assertFalse(any(
                dependency["id"].startswith(name + "-")
                for entry in self.app.callback_map.values()
                for dependency in entry["inputs"] + entry["state"]))
        for retired in ("evaluation-chart",):
            self.assertIsNone(find(self.app.layout, retired))

    def test_idle_and_busy_discovery_polling(self):
        refresh = callback(self.app, "stations-data.data")
        result = refresh(0, None, "gail", [], None, 0)
        self.assertEqual(result[-2:], ("false", True))
        self.manager.guard.acquire()
        try:
            result = refresh(1, None, "isel", [], None, 0)
            self.assertTrue(result[1])
            self.assertEqual(result[-2:], ("true", False))
        finally:
            self.manager.guard.release()

    def test_reload_confirmation_captures_river_without_resetting_data(self):
        actions = callback(self.app, "discovery-request.data")
        with patch("flowmorrow.app.ctx") as context:
            context.triggered_id = "catchment-area-refresh-stations"
            result = actions("gail", 1, 0, 0, None)
            self.assertTrue(result[1])
            self.assertEqual(result[3], {"river": "gail"})
            context.triggered_id = "data-confirm"
            context.triggered = [{"prop_id": "data-confirm.submit_n_clicks"}]
            with patch.object(self.manager, "reload_stations") as reload:
                actions("isel", 1, 1, 0, result[3])
            reload.assert_called_once_with("gail")

    def test_discovery_log_polling_preserves_manual_open_and_close(self):
        self.db.execute("""
            INSERT INTO discovery_runs (id, started_at, status, river_id)
            VALUES ('reload', '2024-01-01', 'running', 'gail')
        """)
        self.db.log_discovery("reload", "Discovering stations")
        refresh = callback(self.app, "stations-data.data")
        # A newly requested reload opens the log once.
        result = refresh(0, None, "gail", [], None, 1)
        self.assertIs(result[4], True)
        # Neither polling nor completion overrides a user's open/closed choice.
        result = refresh(1, None, "gail", [], "reload", 1)
        self.assertIs(result[4], no_update)
        self.db.execute("UPDATE discovery_runs SET status='success' WHERE id='reload'")
        result = refresh(2, None, "gail", [], "reload", 1)
        self.assertIs(result[4], no_update)
        # Automatic discovery does not force the log open, but manual opening sticks.
        result = refresh(0, None, "gail", [], None, 0)
        self.assertIs(result[4], False)
        result = refresh(1, None, "gail", [], "reload", 0)
        self.assertIs(result[4], no_update)

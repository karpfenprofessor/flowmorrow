"""Offline tests for app startup, navigation and callback wiring."""

import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory

from flowmorrow.storage.database import Database

from flowmorrow.app import create_app


def find(component, target):
    if getattr(component, "id", None) == target:
        return component
    children = getattr(component, "children", [])
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        result = find(child, target)
        if result is not None:
            return result
    return None


class AppLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.database = Database(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.database.close)

    def app(self):
        return create_app(self.database)

    def test_header_has_gail_river_selector(self):
        dropdown = find(self.app().layout, "river-selector")
        self.assertEqual([option["value"] for option in dropdown.options], ["gail", "isel"])
        self.assertEqual(dropdown.value, "gail")

    def test_app_starts_idle_with_accessible_status_and_polling_disabled(self):
        layout = self.app().layout
        indicator = find(layout, "global-activity")
        props = indicator.to_plotly_json()["props"]
        self.assertEqual(props["data-active"], "false")
        self.assertEqual(props["data-busy"], "false")
        self.assertEqual(props["data-preparing"], "false")
        self.assertEqual(props["role"], "status")
        self.assertEqual(props["aria-live"], "polite")
        icon = indicator.children[0]
        self.assertEqual(icon.to_plotly_json()["props"]["aria-hidden"], "true")
        self.assertEqual(find(indicator, "activity-label").children, "Idle")
        self.assertTrue(find(layout, "sync-poll").disabled)

    def test_global_activity_tracks_worker_even_for_another_river(self):
        app = self.app()
        callback = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                        if "global-activity.data-busy" in key)
        manager = app.flowmorrow_sync
        self.assertEqual(callback(0, None, "isel", [], None, None, 0)[-2:], ("false", True))
        manager.guard.acquire()
        try:
            self.assertEqual(callback(0, None, "isel", [], None, None, 0)[-2:], ("true", False))
        finally:
            manager.guard.release()
        self.assertEqual(callback(0, None, "isel", [], None, None, 0)[-2:], ("false", True))

    def test_worker_finishing_during_refresh_gets_a_final_poll(self):
        app = self.app()
        callback = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                        if "sync-poll.disabled" in key)
        with patch.object(type(app.flowmorrow_sync), "busy", new_callable=unittest.mock.PropertyMock,
                          side_effect=[True, False]) as busy:
            self.assertFalse(callback(0, None, "gail", [], None, None, 0)[-1])
            self.assertTrue(callback(1, None, "gail", [], None, None, 0)[-1])
            self.assertEqual(busy.call_count, 2)

    def test_selection_updates_sync_button_without_polling(self):
        from test_history import station

        self.database.save_stations([station()], "gail")
        app = self.app()
        callback = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                        if key.startswith("sync-button.disabled@"))
        self.assertTrue(callback("", "", "gail"))
        app.flowmorrow_sync.apply_selection(["1"], "gail")
        self.assertFalse(callback("", "", "gail"))
        app.flowmorrow_sync.guard.acquire()
        try:
            self.assertTrue(callback("", "", "gail"))
        finally:
            app.flowmorrow_sync.guard.release()
        app.flowmorrow_sync.apply_selection([], "gail")
        self.assertTrue(callback("", "", "gail"))

    def test_header_displays_package_version(self):
        for package_version, label in [("0.1.0", "v0.1"), ("0.2.1", "v0.2.1")]:
            with self.subTest(version=package_version), patch("flowmorrow.app.__version__", package_version):
                title = self.app().layout.children[0].children[0]
                version = title.children[2]
                self.assertEqual(version.children, label)
                self.assertEqual(version.title, f"Version {package_version}")

    def test_app_serves_layout(self):
        app = self.app()
        client = app.server.test_client()

        with client.get("/") as page:
            self.assertEqual(page.status_code, 200)
            self.assertIn("<title>flowmorrow</title>", page.text)
            self.assertIn('rel="icon"', page.text)
            self.assertIn("/assets/favicon.ico", page.text)
        for asset in ("favicon.ico", "logo.svg", "curve.svg"):
            with self.subTest(asset=asset), client.get(f"/assets/{asset}") as response:
                self.assertEqual(response.status_code, 200)
        response = client.get("/_dash-layout")
        self.assertEqual(response.status_code, 200)
        self.assertIn("river-selector", response.get_data(as_text=True))
        self.assertIn("station-map", response.get_data(as_text=True))
        self.assertIn("chart-dates", response.get_data(as_text=True))

    def test_daily_stations_start_unchecked_and_chart_has_no_end_date(self):
        app = self.app()
        for table_id in ("sync-stations-table", "weather-stations-table"):
            table = find(app.layout, table_id)
            self.assertEqual(table.selected_row_ids, [])
            self.assertEqual(table.row_selectable, "multi")
        log_panel = find(app.layout, "discovery-log-panel")
        self.assertFalse(log_panel.open)
        self.assertTrue(log_panel.hidden)
        self.assertIsNone(find(app.layout, "chart-dates").end_date)
        self.assertIsNone(find(app.layout, "clear-data"))

    def test_frequency_toggle_defaults_to_hourly_outside_clickable_tabs(self):
        app = self.app()
        toggle = find(app.layout, "model-frequency-toggle")
        props = toggle.to_plotly_json()["props"]
        self.assertIn(toggle, app.layout.children)
        self.assertIsNone(find(find(app.layout, "main-tabs"), toggle.id))
        self.assertEqual(props["role"], "switch")
        self.assertEqual(props["data-frequency"], "hourly")
        self.assertEqual(props["aria-checked"], "true")
        self.assertIn("Historical Measurements", props["aria-label"])
        self.assertEqual(find(app.layout, "main-tabs").children[1].label, "Model")

    def test_catchment_entry_default_and_explicit_frequency_switching(self):
        from dash import no_update

        app = self.app()
        toggle = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                      if "model-frequency-toggle.data-frequency" in key)
        default = app.callback_map["historical-tabs.value"]["callback"].__wrapped__
        self.assertEqual(toggle(0, "daily"), (no_update, no_update))
        self.assertEqual(toggle(1, "daily"), ("hourly", "true"))
        self.assertEqual(toggle(2, "hourly"), ("daily", "false"))
        for frequency in ("daily", "hourly"):
            for trigger in (None, "main-tabs"):
                with patch("flowmorrow.app.ctx") as context:
                    context.triggered_id = trigger
                    self.assertEqual(default("historical", frequency), "catchment-area")
            with patch("flowmorrow.app.ctx") as context:
                context.triggered_id = "model-frequency-toggle"
                self.assertEqual(default("historical", frequency), frequency)
            self.assertIs(default("model", frequency), no_update)
            self.assertIs(default("forecast", frequency), no_update)
        inputs = app.callback_map["historical-tabs.value"]["inputs"]
        self.assertNotIn({"id": "historical-tabs", "property": "value"}, inputs)

    def test_historical_menu_has_daily_hourly_and_catchment_area_station_catalogues(self):
        app = self.app()
        historical = find(app.layout, "main-tabs").children[0]
        self.assertEqual(historical.value, "historical")
        (subtabs,) = historical.children
        self.assertEqual(subtabs.id, "historical-tabs")
        self.assertEqual(subtabs.value, "catchment-area")
        self.assertEqual([(tab.label, tab.value) for tab in subtabs.children],
                         [("Daily", "daily"), ("Hourly", "hourly"),
                          ("Catchment Area", "catchment-area")])
        daily = subtabs.children[0]
        for component_id in ("refresh-stations", "discovery-log-panel", "sync-button",
                             "sync-stations-table", "weather-stations-table", "sync-log-panel",
                             "parameter-selector", "chart-dates",
                             "discharge-chart", "sync-history-panel"):
            self.assertIsNotNone(find(daily, component_id))
        hourly = subtabs.children[1]
        for component_id in ("hourly-water-stations-table", "hourly-weather-stations-table",
                             "hourly-selection-status",
                             "hourly-weather-selection-status"):
            self.assertIsNotNone(find(hourly, component_id))
        self.assertIsNone(find(hourly, "sync-stations-table"))
        self.assertIsNone(find(hourly, "sync-button"))
        self.assertEqual(find(hourly, "hourly-water-stations-table").row_selectable, "multi")
        self.assertEqual(find(hourly, "hourly-weather-stations-table").row_selectable, "multi")
        catchment = subtabs.children[2]
        self.assertIsNone(find(daily, "station-map"))
        self.assertIsNone(find(hourly, "hourly-station-map"))
        self.assertNotIn("station-map.figure", app.callback_map)
        self.assertNotIn("hourly-station-map.figure", app.callback_map)
        self.assertIsNotNone(find(catchment, "catchment-area-station-map"))
        self.assertIsNotNone(find(catchment, "catchment-area-water-stations-table"))
        self.assertIsNotNone(find(catchment, "catchment-area-weather-stations-table"))
        self.assertIsNone(find(catchment, "hourly-water-stations-table"))
        self.assertIsNone(find(catchment, "hourly-weather-stations-table"))
        self.assertEqual(find(catchment, "catchment-area-water-stations-table").row_selectable, "multi")
        self.assertEqual(find(catchment, "catchment-area-weather-stations-table").row_selectable, "multi")

    def test_model_menu_has_preparation_training_and_evaluation(self):
        app = self.app()
        tabs = find(app.layout, "main-tabs")
        self.assertEqual([tab.label for tab in tabs.children],
                         ["Historical Measurements", "Model", "Forecast"])
        self.assertEqual(tabs.value, "historical")
        model = tabs.children[1]
        self.assertEqual(model.value, "model")
        (subtabs,) = model.children
        self.assertEqual(subtabs.id, "model-tabs")
        self.assertEqual(subtabs.value, "preparation")
        self.assertEqual([(tab.label, tab.value) for tab in subtabs.children],
                         [("Preparation", "preparation"), ("Training", "training"),
                          ("Evaluation", "evaluation")])
        self.assertIsNotNone(find(subtabs.children[2], "evaluation-chart"))
        self.assertIsNotNone(find(subtabs.children[1], "training-target"))
        self.assertTrue(find(subtabs.children[1], "training-start").disabled)
        self.assertIsNotNone(find(subtabs.children[0], "preparation-measurements"))
        self.assertIsNotNone(find(subtabs.children[0], "preparation-chart"))
        for side in ("left", "right"):
            selector = find(subtabs.children[0], f"preparation-chart-{side}")
            self.assertTrue(selector.multi)
            self.assertEqual(selector.value, [])
        table = find(subtabs.children[0], "preparation-measurements")
        self.assertEqual(table.selected_row_ids, [])
        self.assertEqual(table.filter_action, "none")
        for kind in ("water", "weather"):
            categories = find(subtabs.children[0], f"preparation-{kind}-categories")
            self.assertTrue(categories.multi)
            self.assertEqual(categories.value, [])
        self.assertTrue(find(subtabs.children[0], "preparation-start").disabled)
        self.assertTrue(find(subtabs.children[0], "preparation-poll").disabled)

    def test_station_table_expands_and_uses_row_checkboxes(self):
        table = find(self.app().layout, "sync-stations-table")
        self.assertEqual(table.page_action, "none")
        self.assertNotIn("maxHeight", table.style_table)
        self.assertNotIn("height", table.style_table)
        self.assertNotIn("overflowY", table.style_table)
        self.assertFalse(getattr(table, "fixed_rows", {}).get("headers", False))
        self.assertFalse(table.cell_selectable)

    def test_station_table_omits_storage_columns_and_explains_sync_time(self):
        table = find(self.app().layout, "sync-stations-table")
        for field in ("coverage", "stored_rows"):
            self.assertNotIn(field, {column["id"] for column in table.columns})
            self.assertNotIn(field, table.tooltip_header)
        self.assertIn("not the date of the latest measurement", table.tooltip_header["last_success"])
        self.assertIn("eHYD", table.tooltip_header["station_id"])
        self.assertIsNone(table.tooltip_duration)

    def test_refresh_keeps_checkboxes_visible_and_locks_reload_while_busy(self):
        app = self.app()
        callback = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                        if "sync-details.children" in key)
        with patch.object(type(app.flowmorrow_sync), "busy", new_callable=unittest.mock.PropertyMock,
                          return_value=True):
            result = callback(0, None, "gail", [], None, None, 0)
        self.assertTrue(result[7])
        self.assertEqual(find(app.layout, "sync-stations-table").row_selectable, "multi")
        self.assertFalse(any("row_selectable" in key for key in app.callback_map))

    def test_successful_selection_save_is_silent_but_errors_are_reported(self):
        app = self.app()
        callback = app.callback_map["selection-status.children"]["callback"].__wrapped__
        with patch.object(app.flowmorrow_sync, "apply_selection") as apply:
            self.assertEqual(callback(["gail:1"], [{"id": "1", "river_id": "gail"}],
                                      "gail", [{"id": "gail:1"}]), "")
            apply.assert_called_once_with(["1"], "gail", kind="water")
        with patch.object(app.flowmorrow_sync, "apply_selection",
                          side_effect=RuntimeError("busy")):
            self.assertIn("Could not save selection: busy",
                          callback(["gail:1"], [{"id": "1", "river_id": "gail"}],
                                   "gail", [{"id": "gail:1"}]))

    def test_each_sync_click_reopens_log_with_a_new_key(self):
        app = self.app()
        callback = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                        if "sync-log-panel.open" in key)
        self.assertEqual(callback(1), (True, "sync-1"))
        self.assertEqual(callback(2), (True, "sync-2"))

    def test_sync_log_matches_discovery_panel_and_uses_plain_text(self):
        app = self.app()
        panel = find(app.layout, "sync-log-panel")
        self.assertEqual(panel.className, find(app.layout, "discovery-log-panel").className)
        self.assertFalse(panel.open)
        self.assertEqual(panel.children[0].children, "Sync log")
        output = panel.children[1]
        self.assertEqual(output.__class__.__name__, "Pre")
        self.assertEqual(output.className, "log-output")
        self.assertEqual(output.role, "log")
        self.assertIsNotNone(find(output, "sync-status"))
        self.assertIsNotNone(find(output, "sync-details"))

    def test_sync_log_keeps_station_results_counts_and_errors(self):
        item = self.database.start_item("test-run", "1")
        self.database.finish_item(item, "failed", error="Example failure", inserted=2, updated=1)
        self.database.execute("""
            INSERT INTO sync_runs (id, started_at, status, message)
            VALUES ('test-run', '2026-12-21T12:00:00', 'failed', 'Sync failed')
        """)
        app = self.app()
        callback = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                        if "sync-details.children" in key)
        result = callback(0, None, "gail", [], None, None, 0)
        self.assertEqual(result[1], "Failed: Sync failed")
        self.assertIn("UTC  1 (HZB 1) / Catalogue check: failed", result[5])
        self.assertIn("; duration: ", result[5])
        self.assertIn("; Error: Example failure", result[5])
        self.assertNotIn("rows parsed", result[5])

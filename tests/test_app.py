"""Tests for the application layout."""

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
        app = self.app()
        header = app.layout.children[0]
        title, indicator, selector = header.children
        (dropdown,) = selector.children

        logo, name, version = title.children
        self.assertEqual(logo.className, "app-logo")
        self.assertEqual(logo.src, "/assets/logo.svg")
        self.assertEqual(logo.alt, "")
        self.assertEqual(name, "flowmorrow")
        self.assertEqual(version.className, "app-version")
        self.assertEqual(app.title, "flowmorrow")
        self.assertIsNone(app.config.update_title)
        self.assertEqual(dropdown.id, "river-selector")
        self.assertEqual(dropdown.options[0]["value"], "gail")
        self.assertEqual(dropdown.options[1], {"label": "Isel", "value": "isel"})
        self.assertEqual(dropdown.value, "gail")
        self.assertEqual(dropdown.placeholder, "Select a river")
        self.assertEqual(indicator.id, "global-activity")

    def test_global_activity_starts_idle_and_is_accessible(self):
        indicator = find(self.app().layout, "global-activity")
        props = indicator.to_plotly_json()["props"]
        self.assertEqual(props["data-active"], "false")
        self.assertEqual(props["data-busy"], "false")
        self.assertEqual(props["data-preparing"], "false")
        self.assertEqual(props["role"], "status")
        self.assertEqual(props["aria-live"], "polite")
        icon = indicator.children[0]
        self.assertEqual(icon.className, "activity-icon")
        self.assertEqual(icon.to_plotly_json()["props"]["aria-hidden"], "true")
        self.assertIsNone(icon.children)
        self.assertEqual(find(indicator, "activity-label").children, "Idle")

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

    def test_polling_starts_disabled(self):
        self.assertTrue(find(self.app().layout, "sync-poll").disabled)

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
        with patch("flowmorrow.app.__version__", "0.1.0"):
            app = self.app()

        title = app.layout.children[0].children[0]
        version = title.children[2]
        self.assertEqual(version.children, "v0.1")
        self.assertEqual(version.className, "app-version")
        self.assertEqual(version.title, "Version 0.1.0")

    def test_header_preserves_nonzero_patch_version(self):
        with patch("flowmorrow.app.__version__", "0.2.1"):
            app = self.app()

        title = app.layout.children[0].children[0]
        self.assertEqual(title.children[2].children, "v0.2.1")

    def test_app_serves_layout(self):
        app = self.app()
        client = app.server.test_client()

        self.assertEqual(client.get("/").status_code, 200)
        response = client.get("/_dash-layout")
        self.assertEqual(response.status_code, 200)
        self.assertIn("river-selector", response.get_data(as_text=True))
        self.assertIn("station-map", response.get_data(as_text=True))
        self.assertIn("chart-dates", response.get_data(as_text=True))

    def test_selection_defaults_empty_and_callbacks_registered(self):
        app = self.app()
        self.assertIsNone(find(app.layout, "station-selector"))
        self.assertIsNone(find(app.layout, "apply-selection"))
        self.assertEqual(find(app.layout, "sync-stations-table").selected_row_ids, [])
        reload_button = find(app.layout, "refresh-stations")
        self.assertEqual(reload_button.children, "Reload Available Stations in Catchment Area")
        tabs = find(app.layout, "main-tabs")
        main = find(app.layout, "historical-tabs").children[0].children[0]
        self.assertEqual(main.children[0].children[1].id, "refresh-stations")
        log_panel = find(main.children[0], "discovery-log-panel")
        self.assertFalse(log_panel.open)
        self.assertTrue(log_panel.hidden)
        self.assertEqual(find(log_panel, "discovery-log").children, "")
        self.assertIsNotNone(find(log_panel, "discovery-log"))
        self.assertIsNotNone(find(log_panel, "discovery-status"))
        self.assertIsNone(find(app.layout, "chart-dates").end_date)
        self.assertEqual(len(app.callback_map), 24)
        self.assertIsNotNone(find(app.layout, "sync-stations-table"))
        tabs = find(app.layout, "main-tabs")
        self.assertEqual(tabs.children[0].label, "Historical Measurements")
        self.assertEqual(tabs.children[2].label, "Forecast")
        self.assertEqual(tabs.children[2].value, "forecast")
        self.assertEqual(find(tabs.children[2], "forecast-tabs").children[0].label, "Weather")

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

    def test_frequency_toggle_changes_default_without_selecting_main_tab(self):
        from dash import no_update

        app = self.app()
        toggle = next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                      if "model-frequency-toggle.data-frequency" in key)
        default = app.callback_map["historical-tabs.value"]["callback"].__wrapped__
        self.assertEqual(toggle(0, "daily"), (no_update, no_update))
        self.assertEqual(toggle(1, "daily"), ("hourly", "true"))
        self.assertEqual(toggle(2, "hourly"), ("daily", "false"))
        for frequency in ("daily", "hourly"):
            self.assertEqual(default("historical", frequency), frequency)
            self.assertIs(default("model", frequency), no_update)
            self.assertIs(default("forecast", frequency), no_update)
        inputs = app.callback_map["historical-tabs.value"]["inputs"]
        self.assertNotIn({"id": "historical-tabs", "property": "value"}, inputs)

    def test_historical_menu_has_daily_and_hourly_station_catalogues(self):
        app = self.app()
        historical = find(app.layout, "main-tabs").children[0]
        self.assertEqual(historical.value, "historical")
        (subtabs,) = historical.children
        self.assertEqual(subtabs.id, "historical-tabs")
        self.assertEqual(subtabs.parent_className, "model-subtabs")
        self.assertEqual(subtabs.value, "hourly")
        self.assertEqual(subtabs.mobile_breakpoint, 0)
        self.assertEqual([(tab.label, tab.value) for tab in subtabs.children],
                         [("Daily", "daily"), ("Hourly", "hourly")])
        for tab in subtabs.children:
            self.assertEqual(tab.className, "model-subtab")
            self.assertEqual(tab.selected_className, "model-subtab--selected")
        daily = subtabs.children[0]
        for component_id in ("refresh-stations", "discovery-log-panel", "sync-button",
                             "sync-stations-table", "weather-stations-table", "sync-log-panel",
                             "station-map", "parameter-selector", "chart-dates",
                             "discharge-chart", "sync-history-panel"):
            self.assertIsNotNone(find(daily, component_id))
        hourly = subtabs.children[1]
        for component_id in ("hourly-water-stations-table", "hourly-weather-stations-table",
                             "hourly-station-map", "hourly-selection-status",
                             "hourly-weather-selection-status"):
            self.assertIsNotNone(find(hourly, component_id))
        self.assertIsNone(find(hourly, "sync-stations-table"))
        self.assertIsNone(find(hourly, "sync-button"))
        self.assertEqual(find(hourly, "hourly-water-stations-table").row_selectable, "multi")
        self.assertEqual(find(hourly, "hourly-weather-stations-table").row_selectable, "multi")

    def test_model_menu_has_preparation_and_empty_training(self):
        app = self.app()
        tabs = find(app.layout, "main-tabs")
        self.assertEqual([tab.label for tab in tabs.children],
                         ["Historical Measurements", "Model", "Forecast"])
        self.assertEqual(tabs.value, "historical")
        self.assertEqual(tabs.mobile_breakpoint, 0)
        model = tabs.children[1]
        self.assertEqual(model.value, "model")
        (subtabs,) = model.children
        self.assertEqual(subtabs.id, "model-tabs")
        self.assertEqual(subtabs.parent_className, "model-subtabs")
        self.assertEqual(subtabs.value, "preparation")
        self.assertEqual(subtabs.mobile_breakpoint, 0)
        self.assertEqual([(tab.label, tab.value) for tab in subtabs.children],
                         [("Preparation", "preparation"), ("Training", "training")])
        self.assertEqual(subtabs.children[1].children, [])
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

    def test_preparation_panels_have_consistent_numbered_headers(self):
        preparation = find(self.app().layout, "preparation-measurements")
        self.assertIsNotNone(preparation)
        panel = find(self.app().layout, "model-tabs").children[0].children[0]
        sections = [panel.children[1], *panel.children[2].children, panel.children[3]]
        for section, number, title in zip(sections, ("1", "2", "3", "4"),
                                           ("Measurements", "Preparation", "Current dataset", "Chart viewer")):
            header = section.children[0]
            self.assertEqual(header.className, "prep-section-heading")
            self.assertEqual(header.children[0].children, number)
            self.assertEqual(header.children[1].children[0].children, title)
        chart = sections[-1]
        labels = [control.children[0].children for control in chart.children[1].children[:2]]
        self.assertEqual(labels, ["Left Y-axis · Weather stations", "Right Y-axis · Water stations"])

    def test_preparation_table_matches_station_table_base_styles(self):
        app = self.app()
        historical = find(app.layout, "sync-stations-table")
        preparation = find(app.layout, "preparation-measurements")
        self.assertEqual(preparation.style_cell, historical.style_cell)
        self.assertEqual(preparation.style_header, historical.style_header)
        self.assertEqual(preparation.style_table, historical.style_table)
        self.assertEqual(preparation.filter_action, "none")
        self.assertFalse(getattr(preparation, "tooltip_header", {}))
        styles = {entry["if"]["column_id"]: entry
                  for entry in preparation.style_cell_conditional}
        self.assertGreater(int(styles["measurement"]["minWidth"][:-2]),
                           int(styles["valid_count"]["minWidth"][:-2]))
        for column in ("first_day", "last_day"):
            self.assertEqual(styles[column]["whiteSpace"], "nowrap")

    def test_station_table_expands_without_vertical_scroll_or_fixed_headers(self):
        table = find(self.app().layout, "sync-stations-table")
        self.assertEqual(table.page_action, "none")
        self.assertNotIn("maxHeight", table.style_table)
        self.assertNotIn("height", table.style_table)
        self.assertNotIn("overflowY", table.style_table)
        self.assertFalse(getattr(table, "fixed_rows", {}).get("headers", False))

    def test_cells_are_not_selectable_but_row_checkboxes_remain(self):
        table = find(self.app().layout, "sync-stations-table")
        self.assertFalse(table.cell_selectable)
        self.assertEqual(table.row_selectable, "multi")

    def test_station_selection_help_is_one_paragraph(self):
        app = self.app()
        main = find(app.layout, "historical-tabs").children[0].children[0]
        station_panel = main.children[1]
        paragraphs = [child for child in station_panel.children if child.__class__.__name__ == "P"]
        self.assertEqual(len(paragraphs), 1)
        self.assertIn("Check stations to include them", paragraphs[0].children)
        self.assertIn("Your selections are saved automatically", paragraphs[0].children)
        self.assertIn("Only active, catalogue-available stations are listed", paragraphs[0].children)
        self.assertIn("checking a station does not start a download", paragraphs[0].children)
        self.assertIn("before changing selections", paragraphs[0].children)
        self.assertEqual(paragraphs[0].className, main.children[0].children[0].className)
        self.assertIs(station_panel.children[1], paragraphs[0])
        self.assertIsNotNone(find(station_panel.children[2], "sync-button"))

    def test_action_labels_and_help_explain_download_and_retention(self):
        app = self.app()
        self.assertEqual(find(app.layout, "sync-button").children, "Check for New Station Data")
        self.assertIsNone(find(app.layout, "clear-data"))
        self.assertFalse(any("clear-data" in str(callback) for callback in app.callback_map.values()))
        self.assertIsNotNone(find(app.layout, "action-status"))
        layout = app.server.test_client().get("/_dash-layout").get_data(as_text=True)
        for text in ("This does not search for additional stations",
                     "retaining dates absent from later downloads",
                     "Shared station data is updated through either river",
                     "Colours do not indicate station health",
                     "different reference elevations"):
            self.assertIn(text, layout)

    def test_map_legend_always_explains_selected_types_and_shared_unselected_style(self):
        app = self.app()
        main = find(app.layout, "historical-tabs").children[0].children[0]
        map_panel = next(panel for panel in main.children
                         if find(panel, "station-map") is not None)
        legend = next(child for child in map_panel.children
                      if getattr(child, "className", None) == "station-map-legend")
        self.assertEqual([entry.children[1] for entry in legend.children], [
            "Water · selected", "Weather · selected", "Not selected · either type",
        ])
        self.assertEqual([entry.children[0].children for entry in legend.children],
                          [None, None, None])
        self.assertEqual([entry.children[0].style["backgroundColor"] for entry in legend.children],
                          ["#0072B2", "#9333EA", "#9ca3af"])
        self.assertEqual([entry.children[0].style["width"] for entry in legend.children],
                          ["14px", "14px", "10px"])
        self.assertEqual([entry.children[0].style["height"] for entry in legend.children],
                          ["14px", "14px", "10px"])
        self.assertEqual(legend.to_plotly_json()["props"]["aria-label"], "Station map legend")
        self.assertFalse(find(app.layout, "station-map").figure.layout.showlegend)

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

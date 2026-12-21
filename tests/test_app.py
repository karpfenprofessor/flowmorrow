"""Tests for the application layout."""

import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory

from flowmorrow.storage.database import Database

from flowmorrow.app import create_app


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
        title, selector = header.children
        (dropdown,) = selector.children

        self.assertEqual(title.children[0], "Flowmorrow")
        self.assertEqual(dropdown.id, "river-selector")
        self.assertEqual(dropdown.options[0]["value"], "gail")
        self.assertEqual(dropdown.value, "gail")
        self.assertEqual(dropdown.placeholder, "Select a river")

    def test_header_displays_package_version(self):
        with patch("flowmorrow.app.__version__", "0.1.0"):
            app = self.app()

        title = app.layout.children[0].children[0]
        version = title.children[1]
        self.assertEqual(version.children, "v0.1")
        self.assertEqual(version.className, "app-version")
        self.assertEqual(version.title, "Version 0.1.0")

    def test_header_preserves_nonzero_patch_version(self):
        with patch("flowmorrow.app.__version__", "0.2.1"):
            app = self.app()

        title = app.layout.children[0].children[0]
        self.assertEqual(title.children[1].children, "v0.2.1")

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
        self.assertIsNone(find(app.layout, "station-selector"))
        self.assertIsNone(find(app.layout, "apply-selection"))
        self.assertEqual(find(app.layout, "sync-stations-table").selected_row_ids, [])
        reload_button = find(app.layout, "refresh-stations")
        self.assertEqual(reload_button.children, "Reload Available Stations in Catchment Area")
        tabs = find(app.layout, "main-tabs")
        main = tabs.children[0].children[0]
        self.assertEqual(main.children[0].children[1].id, "refresh-stations")
        log_panel = find(main.children[0], "discovery-log-panel")
        self.assertFalse(log_panel.open)
        self.assertTrue(log_panel.hidden)
        self.assertEqual(find(log_panel, "discovery-log").children, "")
        self.assertIsNotNone(find(log_panel, "discovery-log"))
        self.assertIsNotNone(find(log_panel, "discovery-status"))
        self.assertIsNone(find(app.layout, "chart-dates").end_date)
        self.assertEqual(len(app.callback_map), 7)
        self.assertIsNotNone(find(app.layout, "sync-stations-table"))
        tabs = find(app.layout, "main-tabs")
        self.assertEqual(tabs.children[0].label, "Historical Measurements")

"""Tests for the application layout."""

import unittest
from unittest.mock import patch

from flowmorrow.app import create_app


class AppLayoutTests(unittest.TestCase):
    def test_header_has_empty_river_selector(self):
        app = create_app()
        header = app.layout.children[0]
        title, selector = header.children
        (dropdown,) = selector.children

        self.assertEqual(title.children[0], "Flowmorrow")
        self.assertEqual(dropdown.id, "river-selector")
        self.assertEqual(dropdown.options, [])
        self.assertIsNone(dropdown.value)
        self.assertEqual(dropdown.placeholder, "Select a river")

    def test_header_displays_package_version(self):
        with patch("flowmorrow.app.__version__", "0.1.0"):
            app = create_app()

        title = app.layout.children[0].children[0]
        version = title.children[1]
        self.assertEqual(version.children, "v0.1")
        self.assertEqual(version.className, "app-version")
        self.assertEqual(version.title, "Version 0.1.0")

    def test_header_preserves_nonzero_patch_version(self):
        with patch("flowmorrow.app.__version__", "0.2.1"):
            app = create_app()

        title = app.layout.children[0].children[0]
        self.assertEqual(title.children[1].children, "v0.2.1")

    def test_app_serves_layout(self):
        app = create_app()
        client = app.server.test_client()

        self.assertEqual(client.get("/").status_code, 200)
        response = client.get("/_dash-layout")
        self.assertEqual(response.status_code, 200)
        self.assertIn("river-selector", response.get_data(as_text=True))

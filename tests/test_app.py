"""Tests for the application layout."""

import unittest

from flowmorrow.app import create_app


class AppLayoutTests(unittest.TestCase):
    def test_header_has_empty_river_selector(self):
        app = create_app()
        header = app.layout.children[0]
        title, selector = header.children
        label, dropdown = selector.children

        self.assertEqual(title.children, "Flowmorrow")
        self.assertEqual(label.children, "River")
        self.assertEqual(label.htmlFor, dropdown.id)
        self.assertEqual(dropdown.id, "river-selector")
        self.assertEqual(dropdown.options, [])
        self.assertIsNone(dropdown.value)
        self.assertEqual(dropdown.placeholder, "Select a river")

    def test_app_serves_layout(self):
        app = create_app()
        client = app.server.test_client()

        self.assertEqual(client.get("/").status_code, 200)
        response = client.get("/_dash-layout")
        self.assertEqual(response.status_code, 200)
        self.assertIn("river-selector", response.get_data(as_text=True))

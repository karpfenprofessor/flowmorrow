"""Offline checks for the custom browser tab icon."""

import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database


class FaviconTests(unittest.TestCase):
    def test_activity_curve_is_served_with_centered_zoom(self):
        with TemporaryDirectory() as directory:
            database = Database(directory)
            try:
                app = create_app(database)
                response = app.server.test_client().get("/assets/curve.svg")
                try:
                    self.assertEqual(response.status_code, 200)
                    svg = ElementTree.fromstring(response.data)
                    self.assertEqual(svg.attrib["viewBox"], "0 0 64 64")
                    curve = svg.find("{http://www.w3.org/2000/svg}path")
                    self.assertIsNotNone(curve)
                    self.assertEqual(
                        curve.attrib["transform"],
                        "translate(32 32) scale(1.5) translate(-32 -32)",
                    )
                finally:
                    response.close()
            finally:
                database.close()

    def test_app_serves_custom_favicon(self):
        with TemporaryDirectory() as directory:
            database = Database(directory)
            try:
                app = create_app(database)
                client = app.server.test_client()
                page = client.get("/").get_data(as_text=True)
                self.assertIn('rel="icon"', page)
                self.assertIn("/assets/favicon.ico", page)
                self.assertIn("<title>flowmorrow</title>", page)

                response = client.get("/assets/favicon.ico")
                self.assertEqual(response.status_code, 200)
                icon = Path(app.config.assets_folder) / "favicon.ico"
                self.assertEqual(response.data, icon.read_bytes())
                reserved, kind, count = struct.unpack_from("<HHH", response.data)
                self.assertEqual((reserved, kind, count), (0, 1, 3))
                sizes = [
                    struct.unpack_from("<BB", response.data, 6 + index * 16)
                    for index in range(count)
                ]
                self.assertEqual(sizes, [(16, 16), (32, 32), (48, 48)])
                response.close()
            finally:
                database.close()

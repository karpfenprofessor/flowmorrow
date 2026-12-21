"""Offline checks for the custom browser tab icon."""

import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from flowmorrow.app import create_app
from flowmorrow.storage.database import Database


class FaviconTests(unittest.TestCase):
    def test_app_serves_custom_favicon(self):
        with TemporaryDirectory() as directory:
            database = Database(directory)
            try:
                app = create_app(database)
                client = app.server.test_client()
                page = client.get("/").get_data(as_text=True)
                self.assertIn('rel="icon"', page)
                self.assertIn("/assets/favicon.ico", page)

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

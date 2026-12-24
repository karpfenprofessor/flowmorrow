"""Offline geometry conversion, replacement and selected-station overlays."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pyproj import CRS, Transformer
import shapefile

from flowmorrow.app import create_app
from flowmorrow.app.views import restore_map_overlay, station_map
from flowmorrow.storage.database import Database
from flowmorrow.storage.lamah import convert_basins, load_matches, load_selected_basins
from helpers import callback, station


class LamaHBasinsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = Database(self.root)
        self.addCleanup(self.db.close)
        self.db.save_stations([station("1"), station("2")])
        self.db.save_stations([station("1")], "isel")
        source = self.root / "lamah-ce"
        attributes = source / "gauges" / "attributes"
        attributes.mkdir(parents=True)
        self.gauges = attributes / "Gauge_attributes.csv"
        self.gauges.write_text("ID;govnr;country\n10;1;AUT\n", encoding="utf-8")
        self.polygons = source / "incremental" / "polygons"
        self.polygons.mkdir(parents=True)
        transformer = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
        ring = [transformer.transform(x, y)
                for x, y in [(12, 46), (12, 47), (13, 47), (13, 46), (12, 46)]]
        with shapefile.Writer(str(self.polygons / "Basins_B")) as writer:
            writer.field("ID", "N")
            writer.poly([ring])
            writer.record(10)
        (self.polygons / "Basins_B.prj").write_text(CRS("EPSG:3035").to_wkt())
        upstream = source / "full-upstream" / "polygons"
        upstream.mkdir(parents=True)
        with shapefile.Writer(str(upstream / "Basins_A")) as writer:
            writer.field("ID", "N")
            writer.poly([[(12, 46), (12, 48), (14, 48), (14, 46), (12, 46)]])
            writer.record(10)
        (upstream / "Basins_A.prj").write_text(CRS("EPSG:4326").to_wkt())

    def test_exact_matching_projected_conversion_and_shared_gauge_river_scope(self):
        rows = convert_basins(self.db, "gail")
        self.assertEqual([row["basin_id"] for row in rows], [10, None])
        self.assertEqual(load_matches(self.root, "isel"), [])
        self.assertEqual(load_matches(self.root, "gail"), rows)
        self.assertEqual(load_selected_basins(self.root, "gail", [])["features"], [])
        feature = load_selected_basins(self.root, "gail", ["1"])["features"][0]
        self.assertEqual(feature["properties"]["basin_id"], 10)
        x, y = feature["geometry"]["coordinates"][0][0]
        self.assertAlmostEqual(x, 12, places=5)
        self.assertAlmostEqual(y, 46, places=5)
        convert_basins(self.db, "isel")
        self.assertEqual(load_selected_basins(self.root, "isel", ["1"])["features"][0]
                         ["properties"]["river"], "isel")

    def test_reload_generates_new_files_removes_previous_and_keeps_unrelated(self):
        convert_basins(self.db, "gail")
        folder = self.root / "catchments" / "gail" / "lamah-b"
        old = json.loads((folder / "current.json").read_text())["generation"]
        unrelated = folder / "notes.txt"
        unrelated.write_text("keep")
        convert_basins(self.db, "gail")
        new = json.loads((folder / "current.json").read_text())["generation"]
        self.assertNotEqual(old, new)
        self.assertFalse((folder / old).exists())
        self.assertTrue((folder / new / "1.geojson").exists())
        self.assertEqual(unrelated.read_text(), "keep")

    def test_failed_conversion_keeps_previous_snapshot(self):
        convert_basins(self.db, "gail")
        before = load_selected_basins(self.root, "gail", ["1"])
        self.gauges.write_text("ID;govnr;country\n99;1;AUT\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Missing B polygons"):
            convert_basins(self.db, "gail")
        self.assertEqual(load_selected_basins(self.root, "gail", ["1"]), before)

    def test_failed_staging_keeps_previous_snapshot(self):
        convert_basins(self.db, "gail")
        before = load_selected_basins(self.root, "gail", ["1"])
        with patch("flowmorrow.storage.lamah._write", side_effect=OSError("disk")):
            with self.assertRaisesRegex(OSError, "disk"):
                convert_basins(self.db, "gail")
        self.assertEqual(load_selected_basins(self.root, "gail", ["1"]), before)

    def test_publication_failure_keeps_both_previous_river_snapshots(self):
        convert_basins(self.db, "gail")
        convert_basins(self.db, "isel")
        pointers = [self.root / "catchments" / river / "lamah-b" / "current.json"
                    for river in ("gail", "isel")]
        before = [path.read_bytes() for path in pointers]
        with patch("flowmorrow.storage.lamah.os.replace", side_effect=OSError("disk")):
            with self.assertRaisesRegex(OSError, "disk"):
                convert_basins(self.db, "gail")
        self.assertEqual([path.read_bytes() for path in pointers], before)
        self.assertEqual(len(load_selected_basins(self.root, "gail", ["1"])["features"]), 1)

    def test_ambiguous_official_ids_are_not_guessed(self):
        self.gauges.write_text("ID;govnr;country\n10;1;AUT\n11;1;AUT\n", encoding="utf-8")
        rows = convert_basins(self.db, "gail")
        self.assertIsNone(rows[0]["basin_id"])
        self.assertEqual(rows[0]["status"], "ambiguous gauge ID")

    def test_app_map_updates_selected_polygons_and_preserves_overlay_choice(self):
        convert_basins(self.db, "gail")
        app = create_app(self.db)
        update = callback(app, "catchment-area-station-map.figure")
        self.db.apply_selection(["1"], "gail", kind="water")
        figure = update([], "gail")
        layers = figure.layout.updatemenus[0].buttons[2].args[0]["map.layers"]
        self.assertEqual(len(layers[0]["source"]["features"]), 1)
        self.db.apply_selection([], "gail", kind="water")
        figure = update([], "gail", relayout={"map.layers": layers})
        self.assertEqual(figure.layout.updatemenus[0].active, 2)
        self.assertEqual(figure.layout.map.layers[0].source["features"], [])
        self.assertEqual(update([], "isel").layout.updatemenus[0].active, 0)

    def test_overlay_off_is_preserved(self):
        figure = restore_map_overlay(station_map([], []), {"map.layers": []})
        self.assertEqual(figure.layout.updatemenus[0].active, 0)

    def test_invalid_pointer_cannot_escape_snapshot_directory(self):
        folder = self.root / "catchments" / "gail" / "lamah-b"
        folder.mkdir(parents=True)
        (folder / "current.json").write_text('{"generation":"../outside"}')
        with self.assertRaisesRegex(ValueError, "Invalid LamaH generation"):
            load_matches(self.root, "gail")

    def test_linked_output_directory_is_not_traversed(self):
        outside = self.root / "outside"
        outside.mkdir()
        folder = self.root / "catchments" / "gail"
        folder.mkdir(parents=True)
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(folder / "lamah-b"), str(outside)],
            capture_output=True,
        ) if os.name == "nt" else None
        if result is None:
            (folder / "lamah-b").symlink_to(outside, target_is_directory=True)
        elif result.returncode:
            self.skipTest("Junction creation unavailable")
        try:
            with self.assertRaisesRegex(ValueError, "Linked catchment path"):
                convert_basins(self.db, "gail")
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            if result is None:
                (folder / "lamah-b").unlink()
            else:
                (folder / "lamah-b").rmdir()

    def test_river_and_type_reload_are_independent(self):
        for river in ("gail", "isel"):
            for basin_type in ("A", "B"):
                convert_basins(self.db, river, basin_type)
        paths = {(river, basin_type): self.root / "catchments" / river /
                 f"lamah-{basin_type.lower()}" / "current.json"
                 for river in ("gail", "isel") for basin_type in ("A", "B")}
        for target in paths:
            with self.subTest(target=target):
                before = {key: path.read_bytes() for key, path in paths.items()}
                convert_basins(self.db, *target)
                for key, path in paths.items():
                    if key == target:
                        self.assertNotEqual(path.read_bytes(), before[key])
                    else:
                        self.assertEqual(path.read_bytes(), before[key])
        a = load_selected_basins(self.root, "gail", ["1"], "A")
        b = load_selected_basins(self.root, "gail", ["1"], "B")
        self.assertNotEqual(a["features"][0]["geometry"], b["features"][0]["geometry"])
        self.assertEqual(a["features"][0]["properties"]["basin_type"], "A")

    def test_other_rivers_missing_polygon_does_not_block_selected_river(self):
        self.db.save_stations([station("3")], "isel")
        self.gauges.write_text("ID;govnr;country\n10;1;AUT\n99;3;AUT\n", encoding="utf-8")
        for basin_type in ("A", "B"):
            with self.subTest(basin_type=basin_type):
                self.assertEqual(len(convert_basins(self.db, "gail", basin_type)), 2)
                with self.assertRaisesRegex(ValueError, f"Missing {basin_type} polygons"):
                    convert_basins(self.db, "isel", basin_type)

    def test_a_overlay_is_preserved_when_selection_becomes_empty(self):
        convert_basins(self.db, "gail", "A")
        self.db.apply_selection(["1"], "gail", kind="water")
        app = create_app(self.db)
        update = callback(app, "catchment-area-station-map.figure")
        figure = update([], "gail")
        layers = figure.layout.updatemenus[0].buttons[3].args[0]["map.layers"]
        self.assertEqual(len(layers[0]["source"]["features"]), 1)
        self.db.apply_selection([], "gail", kind="water")
        figure = update([], "gail", relayout={"map.layers": layers})
        self.assertEqual(figure.layout.updatemenus[0].active, 3)
        self.assertEqual(figure.layout.map.layers[0].source["features"], [])
        self.assertEqual(figure.layout.map.layers[0].source["basin_type"], "A")

    def test_load_buttons_capture_river_and_type(self):
        app = create_app(self.db)
        for basin_type, suffix in (("A", "-a"), ("B", "")):
            load = callback(app, f"catchment-area-lamah{suffix}-status.children")
            with patch("flowmorrow.app.catchment_area.convert_basins", return_value=[]) as convert:
                status, result = load(1, "isel")
            convert.assert_called_once_with(self.db, "isel", basin_type)
            self.assertIn(f"{basin_type} basin polygons for Isel", status)
            self.assertEqual(result["river"], "isel")

    def test_invalid_river_or_type_is_rejected_before_writing(self):
        for river, basin_type in (("unknown", "A"), ("gail", "C")):
            with self.assertRaises(ValueError):
                convert_basins(self.db, river, basin_type)
        self.assertFalse((self.root / "catchments").exists())

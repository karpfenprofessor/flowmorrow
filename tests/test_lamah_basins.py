"""Offline geometry conversion, replacement and selected-station overlays."""

import json
import os
from contextlib import contextmanager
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
        topology = source / "topology"
        topology.mkdir()
        self.topology = topology / "Gauge_hierarchy.csv"
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n10;1;0;0\n", encoding="utf-8")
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
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n99;1;0;0\n", encoding="utf-8")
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
        self.assertEqual(update([], "isel").layout.updatemenus[0].active, 2)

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
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n10;1;0;0\n99;1;0;0\n", encoding="utf-8")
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
            self.assertEqual(status, "")
            self.assertEqual(result["river"], "isel")

    def test_b_links_internal_ids_across_rivers_and_discovery_retains_mapping(self):
        self.db.save_stations([station("3")], "isel")
        self.gauges.write_text("ID;govnr;country\n10;1;AUT\n30;3;AUT\n", encoding="utf-8")
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n"
            "10;1;0;30\n30;2;10;40\n40;3;30;0\n", encoding="utf-8")
        convert_basins(self.db, "gail", "A")
        self.assertIsNone(self.db.query("SELECT lamah_id FROM stations WHERE id='1'")[0]["lamah_id"])
        convert_basins(self.db, "gail", "B")
        row = self.db.query("SELECT * FROM stations WHERE id='1'")[0]
        self.assertEqual((row["lamah_id"], row["lamah_order"]), (10, 1))
        self.assertEqual(row["lamah_downstream_station_id"], "3")
        self.assertEqual(json.loads(row["lamah_upstream_station_ids"]), [])
        downstream = next(row for row in self.db.catchment_stations("gail")
                          if row["id"] == "1")
        self.assertEqual(downstream["lamah_downstream_name"], "Station 3")
        self.assertIsNone(downstream["lamah_downstream_lamah_id"])
        self.db.save_stations([station("1"), station("2")])
        self.assertEqual(self.db.query("SELECT lamah_id FROM stations WHERE id='1'")[0]["lamah_id"], 10)
        # A load must not clear existing B topology.
        convert_basins(self.db, "gail", "A")
        self.assertEqual(self.db.query("SELECT lamah_order FROM stations WHERE id='1'")[0]["lamah_order"], 1)

    def test_unknown_neighbours_are_not_bypassed_and_upstream_uses_internal_ids(self):
        self.db.save_stations([station("3")], "isel")
        self.gauges.write_text("ID;govnr;country\n10;1;AUT\n30;3;AUT\n", encoding="utf-8")
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n"
            "30;1;0;10\n10;2;30;40\n40;3;10;0\n", encoding="utf-8")
        convert_basins(self.db, "gail")
        row = self.db.query("SELECT * FROM stations WHERE id='1'")[0]
        self.assertEqual(json.loads(row["lamah_upstream_station_ids"]), ["3"])
        self.assertIsNone(row["lamah_downstream_station_id"])

    def test_invalid_topology_and_failed_publication_preserve_station_fields(self):
        convert_basins(self.db, "gail")
        before = self.db.query("SELECT * FROM stations")
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n10;2;0;0\n", encoding="utf-8")
        with patch("flowmorrow.storage.lamah.os.replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                convert_basins(self.db, "gail")
        self.assertEqual(self.db.query("SELECT * FROM stations"), before)
        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n10;2;0;10\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "downstream link"):
            convert_basins(self.db, "gail")
        self.assertEqual(self.db.query("SELECT * FROM stations"), before)

    def test_database_failure_after_publication_restores_previous_pointer(self):
        convert_basins(self.db, "gail")
        before = load_selected_basins(self.root, "gail", ["1"])
        transaction = self.db.transaction

        @contextmanager
        def failed_commit():
            with transaction() as con:
                yield con
                raise RuntimeError("commit failed")

        self.topology.write_text(
            "ID;HIERARCHY;NEXTUPID;NEXTDOWNID\n10;2;0;0\n", encoding="utf-8")
        with patch.object(self.db, "transaction", failed_commit):
            with self.assertRaisesRegex(RuntimeError, "commit failed"):
                convert_basins(self.db, "gail")
        self.assertEqual(load_selected_basins(self.root, "gail", ["1"]), before)
        self.assertEqual(self.db.query("SELECT lamah_order FROM stations WHERE id='1'")[0]["lamah_order"], 1)

    def test_existing_database_upgrades_without_losing_catalogue_or_selection(self):
        directory = self.root / "older-database"
        database = Database(directory)
        try:
            database.save_stations([station("42")])
            database.apply_selection(["42"])
            for column in ("lamah_id", "lamah_order", "lamah_upstream_station_ids",
                           "lamah_downstream_station_id"):
                database.execute(f"ALTER TABLE stations DROP COLUMN {column}")
        finally:
            database.close()
        database = Database(directory)
        try:
            row = database.catchment_stations()[0]
            self.assertEqual(row["id"], "42")
            self.assertTrue(row["selected"])
            self.assertIsNone(row["lamah_id"])
            self.assertIsNone(row["lamah_order"])
        finally:
            database.close()

    def test_reimport_clears_obsolete_mapping_for_unmatched_stations(self):
        convert_basins(self.db, "gail")
        self.gauges.write_text("ID;govnr;country\n", encoding="utf-8")
        convert_basins(self.db, "gail")
        row = self.db.query("SELECT * FROM stations WHERE id='1'")[0]
        self.assertIsNone(row["lamah_id"])
        self.assertIsNone(row["lamah_order"])
        self.assertIsNone(row["lamah_upstream_station_ids"])

    def test_b_ramp_is_darkest_at_headwaters_and_a_styling_is_unchanged(self):
        features = [
            {"type": "Feature", "properties": {"lamah_order": order},
             "geometry": {"type": "Polygon", "coordinates": [
                 [[12, 46], [12, 47], [13, 47], [12, 46]]]}}
            for order in (1, 3, 5)
        ]
        source = {"type": "FeatureCollection", "basin_type": "B",
                  "hierarchy_max": 5, "features": features}
        figure = station_map([], [], basins=source, basins_a=source)
        b = figure.layout.updatemenus[0].buttons[2].args[0]["map.layers"]
        a = figure.layout.updatemenus[0].buttons[3].args[0]["map.layers"]
        self.assertEqual([layer["color"] for layer in b[:-1]],
                         ["#3B0F70", "#9A58D0", "#EAD9FF"])
        self.assertTrue(all(layer["color"] == "#54278F" for layer in a))
        self.assertTrue(all(layer["opacity"] == 0.60 for layer in b[:-1]))
        self.assertEqual(b[-1]["color"], "#3B0F70")
        self.assertEqual(b[-1]["opacity"], 1.0)
        self.assertEqual(b[-1]["line"]["width"], 1.5)
        self.assertEqual(a[0]["opacity"], 0.32)
        self.assertEqual(a[-1]["opacity"], 0.9)
        self.assertEqual(a[-1]["line"]["width"], 2)
        self.assertEqual(figure.layout.updatemenus[0].active, 2)
        self.assertEqual([layer.color for layer in figure.layout.map.layers],
                         [layer["color"] for layer in b])
        source["features"] = features[1:2]
        selected = station_map([], [], basins=source)
        self.assertEqual(selected.layout.updatemenus[0].buttons[2].args[0]
                         ["map.layers"][0]["color"], "#9A58D0")

    def test_single_headwater_and_legacy_b_basins_use_dark_fill(self):
        convert_basins(self.db, "gail")
        source = load_selected_basins(self.root, "gail", ["1"])
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    source["features"][0]["properties"].pop("lamah_order")
                    source.pop("hierarchy_max")
                figure = station_map([], [], basins=source)
                self.assertEqual(figure.layout.map.layers[0].color, "#3B0F70")
                self.assertEqual(figure.layout.map.layers[0].opacity, 0.60)

    def test_invalid_river_or_type_is_rejected_before_writing(self):
        for river, basin_type in (("unknown", "A"), ("gail", "C")):
            with self.assertRaises(ValueError):
                convert_basins(self.db, river, basin_type)
        self.assertFalse((self.root / "catchments").exists())

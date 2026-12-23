"""Offline checks for manually curated gauge connectivity."""

import unittest

from flowmorrow.drainage import DRAINAGE, get_drainage
from flowmorrow.rivers import RIVERS


class DrainageTests(unittest.TestCase):
    def test_gail_main_stem_and_tributary(self):
        self.assertEqual(get_drainage("gail"), {
            "212613": "212647",
            "212647": "212670",
            "212670": "212753",
            "212753": "212787",
            "212761": "212787",
            "212787": None,
        })
        links = get_drainage("gail")
        self.assertEqual(
            {station for station, downstream in links.items() if downstream == "212787"},
            {"212753", "212761"},
        )

    def test_ignored_stations_are_unmapped_not_terminal(self):
        links = get_drainage("gail")
        for station in ("213736", "212746"):  # Faak-Poglitsch, Presseggen-See
            self.assertNotIn(station, links)
            self.assertNotIn(station, links.values())
        self.assertIn("212787", links)
        self.assertIsNone(links["212787"])

    def test_all_configured_links_are_closed_and_acyclic(self):
        for river, links in DRAINAGE.items():
            self.assertIn(river, RIVERS)
            for station in links:
                with self.subTest(river=river, station=station):
                    seen = set()
                    current = station
                    while current is not None:
                        self.assertIn(current, links)
                        self.assertNotIn(current, seen, "Drainage links contain a cycle")
                        seen.add(current)
                        current = links[current]

    def test_unmapped_river_has_no_inferred_links(self):
        self.assertEqual(get_drainage("isel"), {})

    def test_unsupported_river_is_rejected(self):
        for river in ("unknown", None):
            with self.subTest(river=river), self.assertRaises(ValueError):
                get_drainage(river)

    def test_returned_links_do_not_mutate_configuration(self):
        links = get_drainage("gail")
        links["212761"] = "212753"
        self.assertEqual(get_drainage("gail")["212761"], "212787")

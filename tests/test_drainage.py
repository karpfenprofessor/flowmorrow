"""Production no longer supplies a hand-curated catchment ordering."""

import unittest

from flowmorrow.drainage import DRAINAGE, get_drainage, upstream_gauges
from flowmorrow.rivers import RIVERS


class DrainageTests(unittest.TestCase):
    def test_no_application_curated_links_or_inferred_ordering(self):
        self.assertEqual(DRAINAGE, {})
        for river in RIVERS:
            self.assertEqual(get_drainage(river), {})
            with self.assertRaisesRegex(ValueError, "no configured"):
                upstream_gauges(river, "212647")

    def test_unsupported_river_is_rejected(self):
        for river in ("unknown", None):
            with self.subTest(river=river), self.assertRaises(ValueError):
                get_drainage(river)

    def test_returned_links_do_not_mutate_configuration(self):
        links = get_drainage("gail")
        links["1"] = "2"
        self.assertEqual(get_drainage("gail"), {})

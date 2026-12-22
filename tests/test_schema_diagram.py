"""Keep the generated DuckDB schema diagram in sync with the database."""

import unittest

from flowmorrow.storage.schema_diagram import (
    DIAGRAM_PATH, GENERATE_COMMAND, current_schema, render_diagram,
)


class SchemaDiagramTests(unittest.TestCase):
    def test_database_diagram_is_current(self):
        expected = render_diagram(current_schema())
        actual = DIAGRAM_PATH.read_text(encoding="utf-8")
        self.assertEqual(
            actual, expected,
            f"Database diagram is out of date. Regenerate it with `{GENERATE_COMMAND}`.",
        )


if __name__ == "__main__":
    unittest.main()

"""Isolated offline UI review: python tests/preview_sync_history.py."""

from tempfile import TemporaryDirectory
from unittest.mock import patch

from flowmorrow.app import create_app
from flowmorrow.app.views import station_map
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from test_history import FakeClient


def preview_app(directory):
    """Create representative history without touching application data or APIs."""
    db = Database(directory)
    client = FakeClient()
    manager = SyncManager(db, lambda: client)
    manager.discover_now()
    manager.apply_selection(["1"])
    db.execute("""
        INSERT INTO sync_runs (id, started_at, finished_at, status, message) VALUES
        ('preview-interrupted', '2026-12-19T08:30:00+00:00',
         '2026-12-19T08:30:12+00:00', 'interrupted', 'Application stopped before sync completed'),
        ('preview-failed', '2026-12-19T09:00:00+00:00',
         '2026-12-19T09:00:03+00:00', 'failed', 'Example connection failure before station processing')
    """)
    client.fail = True
    manager.sync_now()
    partial = db.query("SELECT id FROM sync_runs WHERE status='partial'")[0]["id"]
    db.execute("UPDATE sync_runs SET started_at='2026-12-20T10:00:00+00:00', "
               "finished_at='2026-12-20T10:00:08+00:00' WHERE id=?", [partial])
    db.execute("UPDATE sync_items SET started_at='2026-12-20T10:00:00+00:00', "
               "finished_at='2026-12-20T10:00:08+00:00' WHERE run_id=?", [partial])
    client.fail = False
    manager.sync_now()
    # Keep map display offline too; no external basemap requests in the preview.
    def offline_map(stations, selected, river="gail"):
        figure = station_map(stations, selected, river)
        figure.update_layout(map_style="white-bg")
        return figure

    # Map callbacks resolve their figure builder through this module global.
    offline = patch("flowmorrow.app.station_map", offline_map)
    with offline:
        app = create_app(db, manager)
    return app, offline


if __name__ == "__main__":
    with TemporaryDirectory(prefix="flowmorrow-ui-review-") as directory:
        app, offline = preview_app(directory)
        try:
            with offline:
                print("Offline mock-data review: http://127.0.0.1:8051")
                app.run(host="127.0.0.1", port=8051, debug=False)
        finally:
            app.flowmorrow_database.close()

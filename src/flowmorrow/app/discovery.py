"""Reusable station discovery panel."""

from dash import html


def discovery_panel(prefix=""):
    return html.Section([
        html.P([
            "Find eHYD water stations and GeoSphere weather stations in the selected "
            "catchment, including tributaries. This does not list or download "
            "measurements. All stations start unchecked.",
            html.Br(),
            html.Strong("Reload refreshes this catchment's station links and boundary: "),
            "matching selections, stored data and manual memberships are retained. "
            "Unavailable stations are hidden, not deleted. A failed provider refresh retains "
            "its previous catalogue. Failed discovery can be retried with Reload.",
        ], className="reload-description"),
        html.Button("Reload Available Stations in Catchment Area",
                     id=f"{prefix}refresh-stations", n_clicks=0, className="reload-button"),
        html.Div(id=f"{prefix}action-status", role="status"),
        html.Details([
            html.Summary("Discovery log"),
            html.Div(id=f"{prefix}discovery-status", hidden=True),
            html.Pre(id=f"{prefix}discovery-log", children="",
                     role="log", **{"aria-live": "polite"}),
        ], id=f"{prefix}discovery-log-panel", className="log-panel",
            open=False, hidden=True, key="no-discovery"),
    ], className="panel station-panel reload-panel")

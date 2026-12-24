"""Reusable station discovery panel."""

from dash import html


def discovery_panel(prefix=""):
    return html.Section([
        html.P([
            "Find eHYD water stations and GeoSphere weather stations in the selected "
            "catchment, including tributaries, and list their measurements. This does not download "
            "measurements. All stations start unchecked.",
            html.Br(),
            html.Strong("Reload rebuilds this catchment's station links: "),
            "after confirmation, discovered memberships, selections and discovery logs "
            "are reset. Shared stations, measurements, raw archives and sync history are retained. "
            "Manual memberships are retained. Failed discovery can be retried with Reload.",
        ], className="reload-description"),
        html.Button("Reload Available Stations in Catchment Area",
                    id=f"{prefix}refresh-stations", n_clicks=0, className="reload-button"),
        html.Details([
            html.Summary("Discovery log"),
            html.Div(id=f"{prefix}discovery-status", hidden=True),
            html.Pre(id=f"{prefix}discovery-log", children="",
                     role="log", **{"aria-live": "polite"}),
        ], id=f"{prefix}discovery-log-panel", className="log-panel",
            open=False, hidden=True, key="no-discovery"),
    ], className="panel station-panel reload-panel")

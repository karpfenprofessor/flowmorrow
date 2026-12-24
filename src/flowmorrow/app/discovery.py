"""Reusable station discovery panel."""

from dash import html


def discovery_panel(prefix=""):
    return html.Section([
        html.P([
            "Reload updates the selected catchment's boundary and refreshes the list "
            "of eHYD water stations and GeoSphere weather stations, including stations "
            "on tributaries. It does not download measurements.",
            html.Br(),
            "Selections for stations that are still listed and stored data are kept. "
            "New stations start unchecked. Stations no longer listed by a provider "
            "are hidden, not deleted. If a provider refresh fails, its previous station "
            "list and selections are kept; use Reload to try again.",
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

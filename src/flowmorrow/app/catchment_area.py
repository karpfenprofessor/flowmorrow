"""Catchment Area workspace with a read-only hourly water station catalogue."""

from dash import Input, Output, html

from flowmorrow.app.discovery import discovery_panel
from flowmorrow.app.stations import (
    station_measurement_fields, station_rows, station_table_layout,
)

WATER_TABLE_ID = "catchment-area-water-stations-table"


def layout():
    return html.Main([
        discovery_panel(prefix="catchment-area-"),
        html.Section([
            html.H2("Water Stations in the Catchment Area"),
            html.P("Hourly water stations stored for the selected catchment, with the same "
                   "measurement coverage as the Hourly station catalogue. This table is "
                   "read-only; change station selections in Historical Measurements → Hourly.",
                   className="reload-description"),
            station_table_layout(table_id=WATER_TABLE_ID, hourly=True, selectable=False),
        ], className="panel station-panel"),
    ], className="content-grid hourly-grid")


def register_callbacks(app, database):
    @app.callback(
        Output("catchment-area-refresh-stations", "disabled"),
        Output("catchment-area-discovery-status", "children"),
        Output("catchment-area-discovery-log", "children"),
        Output("catchment-area-discovery-log-panel", "open"),
        Output("catchment-area-discovery-log-panel", "hidden"),
        Output("catchment-area-discovery-log-panel", "key"),
        Input("refresh-stations", "disabled"),
        Input("discovery-status", "children"),
        Input("discovery-log", "children"),
        Input("discovery-log-panel", "open"),
        Input("discovery-log-panel", "hidden"),
        Input("discovery-log-panel", "key"),
    )
    def discovery_progress(disabled, status, log, opened, hidden, key):
        return disabled, status, log, opened, hidden, key

    @app.callback(
        Output(WATER_TABLE_ID, "data"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("hourly-import-result", "data"),
        Input("hourly-weather-result", "data"),
    )
    def update_table(_stations, river, _import=None, _weather=None):
        stations = [station for station in database.hourly_stations(river)
                    if station.get("kind", "water") == "water"]
        return station_rows(stations, station_measurement_fields)[0]

"""Catchment Area workspace with a read-only hourly water station catalogue."""

from dash import Input, Output, html

from flowmorrow.app.stations import (
    station_measurement_fields, station_rows, station_table_layout,
)

WATER_TABLE_ID = "catchment-area-water-stations-table"


def layout():
    return html.Main([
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

"""Hourly station catalogue, saved selections and map.

Hourly measurements and downloads are not implemented yet. Table measurement
columns and map tooltips are intentionally free of Daily data.
"""

from dash import Input, Output, State, html, no_update

from flowmorrow.app.stations import (
    empty_measurement_fields, selected_station_ids, station_rows, station_table_layout,
)
from flowmorrow.app.views import station_map, station_map_panel


def station_measurement_fields(station):
    """Blank measurement cells; later the hourly backend can provide summaries here."""
    return empty_measurement_fields(station)


def layout(map_builder=station_map):
    return html.Main([
        html.Section([
            html.H2("Water Stations in the Catchment Area"),
            html.P("Check stations to include them in hourly views. Hourly selections are saved "
                   "per river and do not change Daily selections or downloads. All new stations "
                   "start unchecked. Measurement information is not available yet.",
                   className="reload-description"),
            html.Div(id="hourly-selection-status", role="status"),
            station_table_layout(table_id="hourly-water-stations-table", hourly=True),
            html.Br(),
            html.H2("Weather Stations in the Catchment Area"),
            html.Div("GeoSphere Austria hourly station catalogue. Check stations independently "
                     "of Daily selections. Hourly measurement information is not available yet.",
                     className="reload-description"),
            html.Div(id="hourly-weather-selection-status", role="status"),
            station_table_layout(weather=True, table_id="hourly-weather-stations-table",
                                 hourly=True),
        ], className="panel station-panel"),
        station_map_panel("hourly-station-map", map_builder, "panel station-panel"),
    ], className="content-grid")


def _table_outputs(stations):
    water = station_rows([s for s in stations if s.get("kind", "water") == "water"],
                         station_measurement_fields)
    weather = station_rows([s for s in stations if s.get("kind") == "weather"],
                           station_measurement_fields)
    return (*water, *weather)


def register_callbacks(app, database, map_builder=station_map):
    @app.callback(
        Output("hourly-water-stations-table", "data"),
        Output("hourly-water-stations-table", "selected_row_ids"),
        Output("hourly-water-stations-table", "selected_rows"),
        Output("hourly-weather-stations-table", "data"),
        Output("hourly-weather-stations-table", "selected_row_ids"),
        Output("hourly-weather-stations-table", "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
    )
    def update_tables(_stations, river):
        return _table_outputs(database.hourly_stations(river))

    @app.callback(
        Output("hourly-selection-status", "children"),
        Input("hourly-water-stations-table", "selected_row_ids"),
        State("river-selector", "value"),
        State("hourly-water-stations-table", "data"),
        prevent_initial_call=True,
    )
    def save_water_selection(selected, river, table_rows):
        return save_selection(selected, river, table_rows, "water")

    @app.callback(
        Output("hourly-weather-selection-status", "children"),
        Input("hourly-weather-stations-table", "selected_row_ids"),
        State("river-selector", "value"),
        State("hourly-weather-stations-table", "data"),
        prevent_initial_call=True,
    )
    def save_weather_selection(selected, river, table_rows):
        return save_selection(selected, river, table_rows, "weather")

    def save_selection(selected, river, table_rows, kind):
        stations = database.hourly_stations(river)
        expected = {f"{river}:{s['id']}" for s in stations
                    if s.get("kind", "water") == kind}
        if {row["id"] for row in table_rows} != expected:
            return no_update
        ids = selected_station_ids(selected, river)
        if ids is None or not set(ids) <= {s["id"] for s in stations
                                            if s.get("kind", "water") == kind}:
            return no_update
        saved = set(database.hourly_enabled_ids(river))
        scoped_saved = {s["id"] for s in stations if s.get("kind", "water") == kind} & saved
        if set(ids) == scoped_saved:
            return no_update
        try:
            database.apply_hourly_selection(ids, river, kind=kind)
            return ""
        except Exception as exc:
            return f"Could not save selection: {exc}."

    @app.callback(
        Output("hourly-station-map", "figure"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("hourly-selection-status", "children"),
        Input("hourly-weather-selection-status", "children"),
    )
    def update_map(_stations, river, _water_status=None, _weather_status=None):
        stations = [{**s, "measurement_details": False}
                    for s in database.hourly_stations(river)]
        return map_builder(stations, [s["id"] for s in stations if s["sync_enabled"]], river)

"""Catchment Area map and the single river-scoped station selection."""

from dash import Input, Output, State, html, no_update

from flowmorrow.app.discovery import discovery_panel
from flowmorrow.app.stations import (
    selected_station_ids, station_measurement_fields, station_rows, station_table_layout,
)
from flowmorrow.app.views import station_map, station_map_panel, restore_map_overlay

WATER_TABLE_ID = "catchment-area-water-stations-table"
WEATHER_TABLE_ID = "catchment-area-weather-stations-table"


def layout(map_builder=station_map):
    return html.Main([
        discovery_panel(prefix="catchment-area-"),
        station_map_panel(
            "catchment-area-station-map", map_builder, "panel station-panel",
            selection_help="Change selections in the station tables below.",
        ),
        *[
            html.Details([
                html.Summary(html.H2(f"{label} Stations in the Catchment Area")),
                html.P(f"Available {kind} stations in the selected catchment. "
                       "Check stations to save this river's selection for Model and Forecast. "
                       "Changing selections does not download or delete measurements. "
                       "Measurement imports from LamaH files are planned, not yet available.",
                       className="reload-description"),
                html.Div(id=f"catchment-area-{kind}-selection-status", role="status"),
                station_table_layout(weather=kind == "weather", table_id=table_id),
            ], id=f"catchment-area-{kind}-stations-panel",
                className="panel station-panel station-catalogue-panel", open=False)
            for kind, label, table_id in (
                ("water", "Water", WATER_TABLE_ID),
                ("weather", "Weather", WEATHER_TABLE_ID),
            )
        ],
    ], className="content-grid catchment-grid")


def register_callbacks(app, database, map_builder=station_map):
    @app.callback(
        Output(WATER_TABLE_ID, "data"),
        Output(WATER_TABLE_ID, "selected_row_ids"),
        Output(WATER_TABLE_ID, "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("historical-tabs", "value"),
    )
    def update_table(_stations, river, _tab=None):
        stations = [station for station in database.catchment_stations(river)
                    if station.get("kind", "water") == "water"]
        return station_rows(stations, station_measurement_fields)

    @app.callback(
        Output(WEATHER_TABLE_ID, "data"),
        Output(WEATHER_TABLE_ID, "selected_row_ids"),
        Output(WEATHER_TABLE_ID, "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("historical-tabs", "value"),
    )
    def update_weather_table(_stations, river, _tab=None):
        stations = [station for station in database.catchment_stations(river)
                    if station.get("kind") == "weather"]
        return station_rows(stations, station_measurement_fields)

    @app.callback(
        Output("catchment-area-water-selection-status", "children"),
        Input(WATER_TABLE_ID, "selected_row_ids"),
        State("river-selector", "value"),
        State(WATER_TABLE_ID, "data"),
        prevent_initial_call=True,
    )
    def save_water_selection(selected, river, table_rows):
        return save_selection(selected, river, table_rows, "water")

    @app.callback(
        Output("catchment-area-weather-selection-status", "children"),
        Input(WEATHER_TABLE_ID, "selected_row_ids"),
        State("river-selector", "value"),
        State(WEATHER_TABLE_ID, "data"),
        prevent_initial_call=True,
    )
    def save_weather_selection(selected, river, table_rows):
        return save_selection(selected, river, table_rows, "weather")

    def save_selection(selected, river, table_rows, kind):
        stations = [station for station in database.catchment_stations(river)
                    if station.get("kind", "water") == kind]
        expected = {f"{river}:{station['id']}" for station in stations}
        if {row["id"] for row in (table_rows or [])} != expected:
            return no_update
        ids = selected_station_ids(selected, river)
        if ids is None or not set(ids) <= {station["id"] for station in stations}:
            return no_update
        saved = set(database.selected_station_ids(river)) & {station["id"] for station in stations}
        if set(ids) == saved:
            return no_update
        try:
            database.apply_selection(ids, river, kind=kind)
            return ""
        except Exception as exc:
            return f"Could not save selection: {exc}."

    @app.callback(
        Output("catchment-area-station-map", "figure"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("catchment-area-water-selection-status", "children"),
        Input("catchment-area-weather-selection-status", "children"),
        Input("discovery-poll", "n_intervals"),
        Input("discovery-request", "data"),
        Input("historical-tabs", "value"),
        State("catchment-area-station-map", "relayoutData"),
    )
    def update_map(_stations, river, _water_status=None, _weather_status=None,
                   _ticks=None, _request=None, _tab=None, relayout=None):
        stations = [{**s, "measurement_details": False}
                     for s in database.catchment_stations(river)]
        return restore_map_overlay(
            map_builder(stations, [s["id"] for s in stations if s["selected"]], river),
            relayout)

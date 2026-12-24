"""Catchment Area map and independently collapsible hourly station selections."""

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
                html.P(f"Hourly {kind} stations stored for the selected catchment, with the same "
                       "measurement coverage as the Hourly station catalogue. This table is "
                       "selectable; check stations to save hourly selections for this river. "
                       "Selections are shared with Hourly and do not change Daily selections, "
                       "start downloads or remove stored measurements.",
                       className="reload-description"),
                html.Div(id=f"catchment-area-{kind}-selection-status", role="status"),
                station_table_layout(weather=kind == "weather", table_id=table_id, hourly=True),
            ], id=f"catchment-area-{kind}-stations-panel",
                className="panel station-panel station-catalogue-panel", open=False)
            for kind, label, table_id in (
                ("water", "Water", WATER_TABLE_ID),
                ("weather", "Weather", WEATHER_TABLE_ID),
            )
        ],
    ], className="content-grid hourly-grid")


def register_callbacks(app, database, map_builder=station_map):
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
        Output(WATER_TABLE_ID, "selected_row_ids"),
        Output(WATER_TABLE_ID, "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("hourly-import-result", "data"),
        Input("hourly-weather-result", "data"),
        Input("historical-tabs", "value"),
    )
    def update_table(_stations, river, _import=None, _weather=None, _tab=None):
        stations = [station for station in database.hourly_stations(river)
                    if station.get("kind", "water") == "water"]
        return station_rows(stations, station_measurement_fields)

    @app.callback(
        Output(WEATHER_TABLE_ID, "data"),
        Output(WEATHER_TABLE_ID, "selected_row_ids"),
        Output(WEATHER_TABLE_ID, "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("hourly-import-result", "data"),
        Input("hourly-weather-result", "data"),
        Input("historical-tabs", "value"),
    )
    def update_weather_table(_stations, river, _import=None, _weather=None, _tab=None):
        stations = [station for station in database.hourly_stations(river)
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
        stations = [station for station in database.hourly_stations(river)
                    if station.get("kind", "water") == kind]
        expected = {f"{river}:{station['id']}" for station in stations}
        if {row["id"] for row in (table_rows or [])} != expected:
            return no_update
        ids = selected_station_ids(selected, river)
        if ids is None or not set(ids) <= {station["id"] for station in stations}:
            return no_update
        saved = set(database.hourly_enabled_ids(river)) & {station["id"] for station in stations}
        if set(ids) == saved:
            return no_update
        try:
            database.apply_hourly_selection(ids, river, kind=kind)
            return ""
        except Exception as exc:
            return f"Could not save selection: {exc}."

    @app.callback(
        Output("catchment-area-station-map", "figure"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("catchment-area-water-selection-status", "children"),
        Input("catchment-area-weather-selection-status", "children"),
        Input("sync-poll", "n_intervals"),
        Input("sync-request", "data"),
        Input("historical-tabs", "value"),
        State("catchment-area-station-map", "relayoutData"),
    )
    def update_map(_stations, river, _water_status=None, _weather_status=None,
                   _ticks=None, _request=None, _tab=None, relayout=None):
        stations = [{**s, "measurement_details": False}
                    for s in database.hourly_stations(river)]
        return restore_map_overlay(
            map_builder(stations, [s["id"] for s in stations if s["sync_enabled"]], river),
            relayout)

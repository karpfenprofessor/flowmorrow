"""Catchment Area map and the single river-scoped station selection."""

from dash import Input, Output, State, dcc, html, no_update

from flowmorrow.app.discovery import discovery_panel
from flowmorrow.app.lamah_import import layout as lamah_import_panel
from flowmorrow.app.stations import (
    selected_station_ids, station_measurement_fields, station_rows, station_table_layout,
)
from flowmorrow.app.views import station_map, station_map_panel, restore_map_overlay
from flowmorrow.storage.lamah import convert_basins, load_matches

WATER_TABLE_ID = "catchment-area-water-stations-table"
WEATHER_TABLE_ID = "catchment-area-weather-stations-table"


def layout(map_builder=station_map):
    return html.Main([
        discovery_panel(prefix="catchment-area-"),
        html.Section([
            html.H2("LamaH A and B Catchment Polygons"),
            html.P("Load local LamaH polygons for all matching database water stations "
                   "in the selected river, including unchecked stations. A basins cover "
                   "the full upstream area of each gauge; B basins cover the incremental "
                   "area between gauges in the complete LamaH network and may leave gaps. "
                   "Each load replaces only the selected river's chosen basin type. "
                   "Choose the corresponding A or B option in the map menu to display "
                   "polygons only for checked water stations. No measurements are imported.",
                   className="reload-description"),
            html.Div([
                html.Button("Load LamaH A Basins", id="catchment-area-load-lamah-a",
                            n_clicks=0, className="reload-button"),
                html.Details([
                    html.Summary("LamaH A log"),
                    html.Div(id="catchment-area-lamah-a-status", role="status"),
                    html.Div(id="catchment-area-lamah-a-matches"),
                ], id="catchment-area-lamah-a-log", className="log-panel", open=False),
                html.Button("Load LamaH B Basins", id="catchment-area-load-lamah",
                            n_clicks=0, className="reload-button"),
                html.Details([
                    html.Summary("LamaH B log"),
                    html.Div(id="catchment-area-lamah-status", role="status"),
                    html.Div(id="catchment-area-lamah-matches"),
                ], id="catchment-area-lamah-log", className="log-panel", open=False),
            ], className="lamah-actions-grid"),
            dcc.Store(id="catchment-area-lamah-a-result"),
            dcc.Store(id="catchment-area-lamah-result"),
        ], className="panel reload-panel"),
        lamah_import_panel(),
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
                       "Import local discharge and B basin weather using the LamaH B Measurements panel.",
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
    def register_lamah_callbacks(basin_type, suffix):
        prefix = f"catchment-area-lamah{suffix}"
        button = f"catchment-area-load-lamah{suffix}"

        @app.callback(
            Output(f"{prefix}-status", "children"),
            Output(f"{prefix}-result", "data"),
            Input(button, "n_clicks"),
            State("river-selector", "value"),
            prevent_initial_call=True,
            running=[(Output(button, "disabled"), True, False)],
        )
        def load_lamah(clicks, river):
            try:
                convert_basins(database, river, basin_type)
                return "", {"river": river, "clicks": clicks}
            except Exception as exc:
                return f"Could not load LamaH {basin_type} polygons: {exc}", no_update

        @app.callback(
            Output(f"{prefix}-matches", "children"),
            Input("river-selector", "value"),
            Input(f"{prefix}-result", "data"),
        )
        def show_lamah_matches(river, _result=None):
            try:
                rows = load_matches(database.directory, river, basin_type)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return f"Could not read saved LamaH {basin_type} matches: {exc}"
            if not rows:
                return html.P(f"No saved LamaH {basin_type} station matches for this river.",
                              className="muted")
            matched = sum(row["basin_id"] is not None for row in rows)
            return html.Div([
                html.P(f"LamaH {basin_type}: {matched} matched; "
                       f"{len(rows) - matched} unmatched stations"),
                html.Ul([
                    html.Li(f"{row['name']} · eHYD {row['station_id']} · "
                            + (f"LamaH {basin_type} {row['basin_id']}"
                               if row["basin_id"] is not None else row["status"]))
                    for row in rows
                ]),
            ])

    register_lamah_callbacks("A", "-a")
    register_lamah_callbacks("B", "")

    @app.callback(
        Output(WATER_TABLE_ID, "data"),
        Output(WATER_TABLE_ID, "selected_row_ids"),
        Output(WATER_TABLE_ID, "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("historical-tabs", "value"),
        Input("catchment-area-lamah-result", "data"),
        Input("lamah-import-result", "data"),
    )
    def update_table(_stations, river, _tab=None, _basins=None, _import=None):
        stations = [station for station in database.catchment_stations(river)
                    if station.get("kind", "water") == "water"]
        stations.sort(key=lambda station: (
            station.get("lamah_id") is None, station.get("lamah_id") or 0,
            station["watercourse"] or "", station["name"] or "", station["id"],
        ))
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
        station_ids = {station["id"] for station in stations}
        ids = selected_station_ids(selected, river)
        if ids is None or not set(ids) <= station_ids:
            return no_update
        saved = set(database.selected_station_ids(river)) & station_ids
        locked = {station["id"] for station in stations
                  if kind == "water" and station.get("lamah_id") is None}
        if (set(ids) & locked) != (saved & locked):
            return no_update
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
        Input("catchment-area-lamah-result", "data"),
        Input("catchment-area-lamah-a-result", "data"),
        State("catchment-area-station-map", "relayoutData"),
    )
    def update_map(_stations, river, _water_status=None, _weather_status=None,
                   _ticks=None, _request=None, _tab=None, _basins=None, _basins_a=None,
                   relayout=None):
        stations = [{**s, "measurement_details": False}
                     for s in database.catchment_stations(river)]
        return restore_map_overlay(
            map_builder(stations, [s["id"] for s in stations if s["selected"]], river),
            relayout)

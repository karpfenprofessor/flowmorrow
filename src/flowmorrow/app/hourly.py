"""Hourly file import, saved measurement summaries, selections and map."""

from uuid import uuid4
from datetime import date, timedelta
from threading import Lock

from dash import Input, Output, State, dcc, html, no_update, set_props

from flowmorrow.app.stations import (
    daily_measurement_fields, selected_station_ids, station_rows, station_table_layout,
)
from flowmorrow.app.views import station_map, station_map_panel
from flowmorrow.hourly import HourlyImporter
from flowmorrow.hourly_weather import HourlyWeatherDownloader


def station_measurement_fields(station):
    fields = daily_measurement_fields(station)
    if not station["measurements"]:
        fields["measurements"] = "No imported hourly data"
    if not station["downloaded_measurements"]:
        fields["downloaded_measurements"] = "None imported"
        fields["measurement_completeness"] = "None imported"
    else:
        for field in ("downloaded_measurements", "measurement_completeness"):
            fields[field] = fields[field].replace("Not downloaded", "No valid readings")
    return fields


def layout(map_builder=station_map):
    return html.Main([
        dcc.Store(id="hourly-import-result"),
        dcc.Store(id="hourly-weather-result"),
        dcc.Interval(id="hourly-weather-poll", interval=1000, disabled=True),
        html.Section([
            html.P([
                "Import hourly discharge files from data/hourly/extracted into the database "
                "for the selected catchment. Stations are matched by exact eHYD ID using "
                "station-manifest.csv. All matching files are imported, regardless of "
                "checkbox selection. No network downloads are made.",
                html.Br(),
                "Re-importing updates matching timestamps and keeps readings omitted from "
                "later files. Failed files keep their previous stored data. Daily measurements "
                "and selections are unchanged. Table coverage is queried from the database.",
            ], className="reload-description"),
            html.Button("Import Hourly Data", id="hourly-import-button", n_clicks=0,
                        className="reload-button"),
            html.Details([
                html.Summary("Import log"),
                html.Pre(id="hourly-import-log", children="", role="log",
                         **{"aria-live": "polite"}),
            ], className="log-panel"),
        ], className="panel station-panel reload-panel"),
        html.Section([
            html.H2("Historical Hourly Weather"),
            html.P("Download precipitation and air temperature for the checked Hourly weather "
                   "stations. Dates are inclusive UTC dates, clipped to available coverage. "
                   "Corrections replace matching hours; omitted hours are retained. "
                   "Weather timestamps are UTC; discharge file times have an unspecified "
                   "timezone and must not be aligned blindly.",
                   className="reload-description"),
            dcc.DatePickerRange(
                id="hourly-weather-dates",
                start_date=(date.today() - timedelta(days=30)).isoformat(),
                end_date=date.today().isoformat(),
                display_format="YYYY-MM-DD",
            ),
            html.Button("Download Hourly Weather", id="hourly-weather-download", n_clicks=0,
                        className="reload-button"),
            html.Div(id="hourly-weather-start-status", role="status"),
            html.Pre(id="hourly-weather-log", role="log", **{"aria-live": "polite"}),
        ], className="panel station-panel reload-panel"),
        html.Section([
            html.H2("Water Stations in the Catchment Area"),
            html.P("Check stations to include them in hourly views. Hourly selections are saved "
                   "per river and do not change Daily selections or downloads. All new stations "
                   "start unchecked. Importing files is independent of these selections.",
                   className="reload-description"),
            html.Div(id="hourly-selection-status", role="status"),
            station_table_layout(table_id="hourly-water-stations-table", hourly=True),
            html.Br(),
            html.H2("Weather Stations in the Catchment Area"),
            html.Div("GeoSphere Austria hourly station catalogue. Check stations independently "
                     "of Daily selections. The local discharge files do not contain weather data.",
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


def register_callbacks(app, database, map_builder=station_map, sync_manager=None):
    importer = HourlyImporter(database)
    downloader = HourlyWeatherDownloader(
        database, sync_manager.guard if sync_manager is not None else Lock())
    app.flowmorrow_hourly_weather = downloader

    @app.callback(
        Output("hourly-weather-start-status", "children"),
        Output("hourly-weather-poll", "disabled", allow_duplicate=True),
        Output("sync-poll", "disabled", allow_duplicate=True),
        Input("hourly-weather-download", "n_clicks"),
        State("river-selector", "value"),
        State("hourly-weather-dates", "start_date"),
        State("hourly-weather-dates", "end_date"),
        prevent_initial_call=True,
    )
    def download_weather(clicks, river, start, end):
        if not clicks:
            return (no_update,) * 3
        try:
            if not start or not end:
                return "Choose both UTC dates.", no_update, no_update
            if not downloader.start(river, start, end):
                return "Wait for the current discovery or download to finish.", no_update, no_update
            return "Hourly weather download started.", False, False
        except Exception as exc:
            return f"Could not start hourly weather download: {exc}", no_update, no_update

    @app.callback(
        Output("hourly-weather-result", "data"),
        Output("hourly-weather-log", "children"),
        Output("hourly-weather-download", "disabled"),
        Output("hourly-weather-poll", "disabled"),
        Input("hourly-weather-poll", "n_intervals"),
        Input("river-selector", "value"),
        State("hourly-weather-result", "data"),
    )
    def weather_progress(_ticks, river, previous):
        state = downloader.state()
        return (state if state != previous else no_update,
                state["log"] if state and state["river"] == river else "",
                bool(state and state["busy"]), not bool(state and state["busy"]))

    @app.callback(
        Input("hourly-import-button", "n_clicks"),
        State("river-selector", "value"), prevent_initial_call=True,
        running=[(Output("hourly-import-button", "disabled"), True, False),
                 (Output("hourly-import-button", "children"), "Importing…", "Import Hourly Data")],
    )
    def import_files(clicks, river):
        if clicks:
            log = importer.run(river)
            set_props("hourly-import-result", {
                "data": {"river": river, "log": log, "id": uuid4().hex},
            })

    @app.callback(
        Output("hourly-import-log", "children"),
        Input("hourly-import-result", "data"),
        Input("river-selector", "value"),
    )
    def import_log(result, river):
        return result["log"] if result and result["river"] == river else ""

    @app.callback(
        Output("hourly-water-stations-table", "data"),
        Output("hourly-water-stations-table", "selected_row_ids"),
        Output("hourly-water-stations-table", "selected_rows"),
        Output("hourly-weather-stations-table", "data"),
        Output("hourly-weather-stations-table", "selected_row_ids"),
        Output("hourly-weather-stations-table", "selected_rows"),
        Input("stations-data", "data"),
        Input("river-selector", "value"),
        Input("hourly-import-result", "data"),
        Input("hourly-weather-result", "data"),
    )
    def update_tables(_stations, river, _result=None, _weather=None):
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

"""Historical measurements UI with independently saved river selections."""

from datetime import date, timedelta
import json
from uuid import uuid4

from dash import Dash, Input, Output, State, ctx, dash_table, dcc, html, no_update

from flowmorrow import __version__
from flowmorrow.app.history import duration, history_view
from flowmorrow.app import weather
from flowmorrow.app.preparation import (
    layout as preparation_layout, register_callbacks as register_preparation_callbacks,
)
from flowmorrow.app.views import (
    COLORS, PARAMETERS, SELECTED_MARKER_SIZE, UNSELECTED_COLOR, UNSELECTED_MARKER_SIZE,
    chart, station_map,
)
from flowmorrow.formatting import measurement_label
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager
from flowmorrow.rivers import RIVERS, get_river


def station_table_layout(weather=False):
    """Keep both catalogues' selection, coverage columns and styling identical."""
    columns = [
        ("Station", "name"), ("GeoSphere ID" if weather else "HZB ID", "station_id"),
        ("History / elevation" if weather else "Watercourse", "watercourse"),
        ("Official status", "official_status"), ("Catalogue", "catalogue"),
        ("Available measurements", "measurements"),
        ("Downloaded measurements", "downloaded_measurements"),
        ("Measurement completeness", "measurement_completeness"),
        ("Last successful sync (UTC)", "last_success"),
    ]
    return dash_table.DataTable(
        id="weather-stations-table" if weather else "sync-stations-table",
        columns=[{"name": name, "id": key} for name, key in columns],
        data=[], row_selectable="multi", selected_row_ids=[], selected_rows=[],
        tooltip_header={
            "station_id": "Station identifier used by GeoSphere Austria." if weather else
                          "Station identifier used by eHYD.",
            "watercourse": "Combined histories join station records. Do not select both a combined "
                           "history and its components. Elevation is in metres." if weather else
                           "Station watercourse.",
            "official_status": "Whether the station is active or closed, not whether "
                               "historical measurements are available.",
            "catalogue": "Whether the station has an available provider catalogue entry.",
            "measurements": "Provider-supported daily parameters; some may have no readings at this "
                            "station. Actual coverage is shown after download." if weather else
                            "Measurement types found during station discovery; "
                            "these may not have been downloaded yet.",
            "downloaded_measurements": "First and last stored non-missing measurement dates per series; "
                                      "gaps may exist within this range. Not downloaded means no "
                                      "non-missing values are stored.",
            "measurement_completeness": "Expected calendar days or months between the first and last "
                                       "stored non-missing dates, inclusive. Missing includes null "
                                       "values and absent dates within that range. "
                                       "Percentage = missing / expected × 100.",
            "last_success": "When the last successful download finished (UTC), "
                            "not the date of the latest measurement.",
        },
        tooltip_delay=200, tooltip_duration=None, sort_action="native",
        page_action="none", cell_selectable=False,
        style_table={"overflowX": "auto"},
        style_cell={"textAlign": "left", "fontFamily": "inherit", "fontSize": 12,
                    "padding": "9px", "whiteSpace": "normal", "height": "auto",
                    "minWidth": "90px", "maxWidth": "260px"},
        style_header={"fontWeight": "600", "backgroundColor": "#edf3f6"},
        style_cell_conditional=[
            {"if": {"column_id": column}, "whiteSpace": "pre-line",
             "minWidth": "280px", "maxWidth": "360px"}
            for column in ("downloaded_measurements", "measurement_completeness")
        ],
    )


def create_app(database=None, sync_manager=None) -> Dash:
    """Create the viewer; discovery begins on the first browser visit, not import."""
    database = database or Database()
    manager = sync_manager or SyncManager(database)
    app = Dash(__name__, title="flowmorrow", update_title=None)
    app.flowmorrow_database = database
    app.flowmorrow_sync = manager
    start, end = database.default_range()
    app.layout = html.Div([
        html.Header([
            html.H1([
                html.Img(src=app.get_asset_url("logo.svg"), className="app-logo", alt=""),
                "flowmorrow",
                html.Span(f"v{__version__.removesuffix('.0')}", className="app-version",
                          title=f"Version {__version__}"),
            ], className="app-name"),
            html.Div([
                html.Span(className="activity-icon", **{"aria-hidden": "true"}),
                html.Span("Idle", id="activity-label", className="visually-hidden"),
            ], id="global-activity", className="global-activity", role="status",
                title="Idle", **{"aria-live": "polite", "data-active": "false",
                               "data-busy": "false", "data-preparing": "false"}),
            html.Div([
                dcc.Dropdown(id="river-selector", options=[
                    {"label": r.label, "value": r.id} for r in RIVERS.values()],
                             value="gail", clearable=False, placeholder="Select a river"),
            ], className="river-selector"),
        ], className="app-header"),
        dcc.Tabs(id="main-tabs", value="historical", mobile_breakpoint=0, children=[
            dcc.Tab(label="Historical Measurements", value="historical", children=[
                dcc.Tabs(id="historical-tabs", value="daily", mobile_breakpoint=0,
                         parent_className="model-subtabs", children=[
                    dcc.Tab(label="Daily", value="daily", children=[
                        html.Main([
                            html.Section([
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
                                            id="refresh-stations", n_clicks=0, className="reload-button"),
                                html.Details([
                                    html.Summary("Discovery log"),
                                    html.Div(id="discovery-status", hidden=True),
                                    html.Pre(id="discovery-log", children="",
                                             role="log", **{"aria-live": "polite"}),
                                ], id="discovery-log-panel", className="log-panel",
                                    open=False, hidden=True, key="no-discovery"),
                            ], className="panel station-panel reload-panel"),
                            html.Section([
                                html.H2("Water Stations in the Catchment Area"),
                                html.P("Check stations to include them in data downloads and the chart. "
                                        "All new stations start unchecked. Your selections are saved automatically; "
                                        "checking a station does not start a download. Unchecking removes it from "
                                        "the chart and future downloads but keeps its stored data. "
                                        "Only active, catalogue-available stations are listed. "
                                        "Wait for discovery or a data download to finish before changing selections.",
                                        className="reload-description"),
                                html.Div([
                                    html.Button("Check for New Station Data", id="sync-button", n_clicks=0),
                                ], className="button-row"),
                                html.Div([
                                    html.P([
                                        html.Strong("Check for New Station Data: "),
                                        "download available measurements for checked stations. The first check "
                                        "imports their available history; later checks add new measurements and "
                                        "update revised values while retaining dates absent from later downloads. "
                                        "Shared station data is updated through either river. "
                                        "This does not search for additional stations.",
                                    ]),
                                ], className="action-help"),
                                html.Div(id="action-status", role="status"),
                                html.Div(id="selection-status", role="status"),
                                station_table_layout(),
                                html.Br(),
                                html.H2("Weather Stations in the Catchment Area"),
                                html.Div(
                                    "GeoSphere Austria daily histories. Use the same download button for checked "
                                    "stations in either table. Combined histories and their component records are "
                                    "listed separately; choose one representation, not both. Available measurements "
                                    "are supported parameters, not a guarantee of readings at every station. "
                                    "Historical station locations can differ from a combined history's location.",
                                    className="reload-description"),
                                html.Div(id="weather-selection-status", role="status"),
                                station_table_layout(weather=True),
                                html.Details([
                                    html.Summary("Sync log"),
                                    html.Pre([
                                        html.Span(id="sync-status", role="status"),
                                        "\n",
                                        html.Span(id="sync-details"),
                                    ], className="log-output", role="log", **{"aria-live": "polite"}),
                                ], id="sync-log-panel", className="log-panel", open=False, key="no-sync"),
                            ], className="panel station-panel"),
                            html.Section([
                                html.H2("Station map"),
                                html.P("Selected water stations are blue; selected weather stations are purple. "
                                        "Stations not selected are smaller grey circles. "
                                        "Colours do not indicate station health or data availability. "
                                        "Change selections in the tables above.",
                                        className="muted"),
                                html.Ul([
                                    html.Li([
                                         html.Span(className="station-map-symbol",
                                                   style={"backgroundColor": color,
                                                          "width": f"{size}px", "height": f"{size}px"},
                                                  **{"aria-hidden": "true"}),
                                        label,
                                    ])
                                     for label, color, size in (
                                         ("Water · selected", COLORS["water"], SELECTED_MARKER_SIZE),
                                         ("Weather · selected", COLORS["weather"], SELECTED_MARKER_SIZE),
                                         ("Not selected · either type", UNSELECTED_COLOR, UNSELECTED_MARKER_SIZE),
                                    )
                                ], className="station-map-legend", **{"aria-label": "Station map legend"}),
                                dcc.Graph(id="station-map", figure=station_map([], [])),
                                html.P("Station data: eHYD / BMLUK; GeoSphere Austria (CC BY 4.0). Catchment: NGP 2021, "
                                       "BMLUK / Umweltbundesamt (CC BY 4.0). "
                                       "Map data: © OpenStreetMap contributors, SRTM. "
                                       "Map style: © OpenTopoMap (CC-BY-SA 3.0).",
                                       className="muted attribution"),
                            ], className="panel"),
                            html.Section([
                                html.H2("Chart viewer"),
                                html.P("Choose a measurement and date range to view stored data for checked "
                                       "stations. If no measurements appear, check the station selections and "
                                       "date range, then use Check for New Station Data to download measurements.",
                                       className="muted"),
                                html.Div([
                                    html.Div([
                                        html.Label("Measurement", htmlFor="parameter-selector"),
                                        dcc.Dropdown(id="parameter-selector", value="discharge",
                                                     clearable=False, options=[
                                                         {"label": title, "value": key}
                                                         for key, (title, _) in PARAMETERS.items()
                                                     ]),
                                    ]),
                                    html.Div([
                                        html.Label("Date range (inclusive)"),
                                        dcc.DatePickerRange(id="chart-dates", start_date=start,
                                                            end_date=end, display_format="YYYY-MM-DD"),
                                    ]),
                                ], className="chart-controls"),
                                html.P(id="coverage-label", className="muted"),
                                dcc.Graph(id="discharge-chart", figure=chart([], "discharge", start, end)),
                                html.P("Monthly temperature is labelled monthly. Gaps indicate missing "
                                       "measurements and are not filled. Historical water levels may use "
                                       "different reference elevations, so values across those changes "
                                        "may not be directly comparable. Weather dates use provider observation "
                                        "windows, which vary by parameter (not necessarily midnight to midnight). "
                                        "Quality flags and original values are retained; readings are not "
                                        "filtered by quality. No-precipitation/no-snow codes are plotted as zero.",
                                       className="muted"),
                            ], className="panel"),
                            html.Details([
                                html.Summary("Sync history", id="sync-history-summary"),
                                html.Div(id="sync-history"),
                            ], id="sync-history-panel", className="panel history-panel", open=False),
                        ], className="content-grid"),
                    ], className="model-subtab", selected_className="model-subtab--selected"),
                    dcc.Tab(label="Hourly", value="hourly", children=[],
                            className="model-subtab", selected_className="model-subtab--selected"),
                ]),
            ]),
            dcc.Tab(label="Model", value="model", children=[
                dcc.Tabs(id="model-tabs", value="preparation", mobile_breakpoint=0,
                         parent_className="model-subtabs", children=[
                    dcc.Tab(label="Preparation", value="preparation", children=[preparation_layout()],
                            className="model-subtab", selected_className="model-subtab--selected"),
                    dcc.Tab(label="Training", value="training", children=[],
                            className="model-subtab", selected_className="model-subtab--selected"),
                ]),
            ]),
            dcc.Tab(label="Forecast", value="forecast", children=[
                dcc.Tabs(id="forecast-tabs", value="weather", mobile_breakpoint=0,
                         parent_className="model-subtabs", children=[
                    dcc.Tab(label="Weather", value="weather", children=weather.layout(),
                            className="model-subtab", selected_className="model-subtab--selected"),
                ]),
            ]),
        ]),
        html.Button([
            html.Span("Daily", className="frequency-daily"),
            html.Span("Hourly", className="frequency-hourly"),
        ], id="model-frequency-toggle", className="model-frequency-toggle",
            n_clicks=0, type="button", role="switch",
            title="Default subtab when opening Historical Measurements",
            **{"aria-label": "Hourly default for Historical Measurements",
               "aria-checked": "false", "data-frequency": "daily"}),
        dcc.Store(id="sync-request"),
        dcc.Store(id="forecast-result"),
        dcc.Store(id="pending-action"),
        dcc.Store(id="discovery-log-run"),
        dcc.Store(id="stations-data", data=[]),
        dcc.Store(id="sync-history-data"),
        dcc.Store(id="preparation-selection-context"),
        dcc.Store(id="latest-discharge-date", data={"river": "gail", "latest": end}),
        dcc.ConfirmDialog(id="data-confirm"),
        dcc.Interval(id="sync-poll", interval=2000, n_intervals=0, disabled=True),
    ], className="app-shell")

    @app.callback(
        Output("model-frequency-toggle", "data-frequency"),
        Output("model-frequency-toggle", "aria-checked"),
        Input("model-frequency-toggle", "n_clicks"),
        State("model-frequency-toggle", "data-frequency"),
        prevent_initial_call=True,
    )
    def toggle_frequency(clicks, frequency):
        if not clicks:
            return no_update, no_update
        hourly = frequency != "hourly"
        return ("hourly" if hourly else "daily"), ("true" if hourly else "false")

    @app.callback(
        Output("historical-tabs", "value"),
        Input("main-tabs", "value"),
        Input("model-frequency-toggle", "data-frequency"),
    )
    def historical_default(main_tab, frequency):
        # Manual subtab choices do not change the default; apply it on entry.
        if main_tab != "historical":
            return no_update
        return "hourly" if frequency == "hourly" else "daily"

    @app.callback(
        Output("sync-log-panel", "open"), Output("sync-log-panel", "key"),
        Input("sync-button", "n_clicks"),
        prevent_initial_call=True,
    )
    def open_sync_log(clicks):
        if not clicks:
            return no_update, no_update
        # Remount the native details element to reopen it after manual collapse.
        return True, f"sync-{clicks}"

    @app.callback(
        Output("sync-request", "data"),
        Output("data-confirm", "displayed"), Output("data-confirm", "message"),
        Output("pending-action", "data"),
        Output("action-status", "children"),
        Input("river-selector", "value"), Input("refresh-stations", "n_clicks"),
        Input("sync-button", "n_clicks"),
        Input("data-confirm", "submit_n_clicks"),
        Input("data-confirm", "cancel_n_clicks"),
        State("pending-action", "data"),
    )
    def actions(river, _refresh, _sync, _submit, _cancel, pending):
        trigger = ctx.triggered_id
        token = {"river": river, "token": uuid4().hex}
        try:
            config = get_river(river)
            if trigger in (None, "river-selector"):
                manager.start_discovery(river, automatic=True)
                return token, False, "", None, ""
            if trigger == "refresh-stations":
                return (no_update, True,
                        f"Rebuild {config.label}'s discovered station links and reset its selections "
                        "and discovery logs? Shared stations, measurements, CSVs and sync history "
                        "will be retained.",
                        {"kind": "reload", "river": river}, "")
            elif trigger == "sync-button":
                manager.start(river)
            elif trigger == "data-confirm":
                if ctx.triggered[0]["prop_id"].endswith("cancel_n_clicks") or not pending:
                    return no_update, False, "", None, ""
                if pending["kind"] == "reload":
                    manager.reload_stations(pending["river"])
            else:
                return (no_update,) * 5
            return token, False, "", None, ""
        except Exception as exc:
            return token, False, "", None, f"Could not complete action: {exc}"

    @app.callback(
        Output("stations-data", "data"),
        Output("sync-status", "children"), Output("sync-button", "disabled"),
        Output("latest-discharge-date", "data"), Output("sync-history", "children"),
        Output("sync-details", "children"), Output("discovery-status", "children"),
        Output("refresh-stations", "disabled"),
        Output("discovery-log", "children"), Output("discovery-log-panel", "open"),
        Output("discovery-log-panel", "hidden"),
        Output("discovery-log-panel", "key"),
        Output("discovery-log-run", "data"),
        Output("sync-history-summary", "children"),
        Output("sync-history-data", "data"),
        Output("global-activity", "data-busy"),
        Output("sync-poll", "disabled"),
        Input("sync-poll", "n_intervals"), Input("sync-request", "data"),
        Input("river-selector", "value"),
        State("stations-data", "data"), State("latest-discharge-date", "data"),
        State("discovery-log-run", "data"),
        State("refresh-stations", "n_clicks"),
        State("sync-history-data", "data"),
    )
    def refresh(_ticks, _request, river, previous_stations, previous_latest, previous_discovery,
                 reload_clicks, previous_history=None):
        # Retry automatic startup after another river's worker releases the guard.
        # A recorded discovery failure still requires explicit Reload.
        if _request and _request.get("river") == river:
            manager.start_discovery(river, automatic=True)
        # Snapshot before reading data: if the worker finishes during this refresh,
        # keep polling for one final refresh of its completed results.
        busy = manager.busy
        stations = database.stations(river)
        for station in stations:
            for key in ("first_discharge", "last_discharge"):
                if station[key] is not None:
                    station[key] = station[key].isoformat()
        runs = database.query("SELECT * FROM sync_runs WHERE river_id=? ORDER BY started_at DESC LIMIT 20",
                              [river])
        latest = runs[0] if runs else None
        status = f"{latest['status'].capitalize()}: {latest['message']}" if latest else (
            "No measurements downloaded yet. Check stations, then click Check for New Station Data.")
        history_items = database.query("""
            SELECT i.*, s.name AS station_name, se.parameter, se.frequency, se.unit
            FROM sync_items i
            LEFT JOIN stations s ON s.id=i.station_id
            LEFT JOIN series se ON se.id=i.series_id
            WHERE i.run_id IN (SELECT id FROM sync_runs WHERE river_id=? ORDER BY started_at DESC LIMIT 20)
            ORDER BY i.started_at, i.id
        """, [river])
        for item in history_items:
            for field in ("first_day", "last_day"):
                if item[field] is not None:
                    item[field] = item[field].isoformat()
        history_data = {"river": river, "runs": runs, "items": history_items}
        if history_data == previous_history:
            history_summary, history = no_update, no_update
        else:
            history_summary, history = history_view(runs, history_items)
        items = database.query("""
            SELECT s.name, i.*, se.parameter, se.frequency, se.unit
            FROM sync_items i LEFT JOIN stations s ON s.id=i.station_id
            LEFT JOIN series se ON se.id=i.series_id
            WHERE run_id=? ORDER BY started_at
        """, [latest["id"]]) if latest else []
        details = "\n".join(
            f"{i['started_at'][:19]} UTC  {i['name'] or i['station_id']} "
            + (f"(GeoSphere {i['station_id'].split(':')[-1]}) / "
               if i["station_id"].startswith("geosphere:") else f"(HZB {i['station_id']}) / ")
            + f"{measurement_label(i) if i['series_id'] else 'Catalogue check'}: "
            f"{i['status']}"
            + (f"; {i['inserted']} new; {i['updated']} revised; {i['row_count']} rows parsed"
               if i["series_id"] and i["status"] == "success" else "")
            + (f"; downloaded dates {i['first_day']} → {i['last_day']}"
               if i["first_day"] and i["last_day"] else "")
            + f"; duration: {duration(i['started_at'], i['finished_at'], i['status'] == 'running')}"
            + (f"; Error: {i['error']}" if i["error"] else "")
            for i in items
        )
        discovery = database.query(
            "SELECT * FROM discovery_runs WHERE river_id=? ORDER BY started_at DESC LIMIT 1", [river])
        discovery_status = (f"Discovery {discovery[0]['status']}: {discovery[0]['message']}"
                            if discovery else "Station catalogue not yet discovered.")
        discovery_id = discovery[0]["id"] if discovery else None
        events = database.query("""
            SELECT created_at, message FROM discovery_events
            WHERE run_id=? ORDER BY created_at, rowid
        """, [discovery_id]) if discovery_id else []
        log = "\n".join(f"{e['created_at'][:19]} UTC  {e['message']}" for e in events)
        latest_date = {"river": river, "latest": database.default_range(river)[1]}
        changed = stations != previous_stations
        open_log = bool(reload_clicks and discovery_id and discovery_id != previous_discovery)
        # A new key reopens native <details> even if the user collapsed the
        # previous run without changing React's last rendered `open` property.
        return (stations if changed else no_update,
                status, busy or not database.selected_stations(river),
                latest_date if latest_date != previous_latest else no_update,
                history, details, discovery_status, busy,
                log,
                True if open_log else no_update,
                not bool(events),
                discovery_id if open_log else no_update,
                discovery_id, history_summary,
                history_data if history_data != previous_history else no_update,
                "true" if busy else "false", not busy)

    @app.callback(
        Output("sync-button", "disabled", allow_duplicate=True),
        Input("selection-status", "children"),
        Input("weather-selection-status", "children"),
        State("river-selector", "value"),
        prevent_initial_call=True,
    )
    def sync_available(_selection, _weather_selection, river):
        return manager.busy or not database.selected_stations(river)

    @app.callback(
        Output("sync-stations-table", "data"), Output("sync-stations-table", "selected_row_ids"),
        Output("sync-stations-table", "selected_rows"),
        Input("stations-data", "data"),
    )
    def station_table(stations):
        return table_rows([s for s in stations if s.get("kind", "water") == "water"])

    @app.callback(
        Output("weather-stations-table", "data"),
        Output("weather-stations-table", "selected_row_ids"),
        Output("weather-stations-table", "selected_rows"),
        Input("stations-data", "data"),
    )
    def weather_table(stations):
        return table_rows([s for s in stations if s.get("kind") == "weather"])

    def table_rows(stations):
        rows = [{
            "id": f"{s['river_id']}:{s['id']}", "station_id": s["id"].removeprefix("geosphere:"),
            "name": s["name"], "watercourse": weather_description(s) if s.get("kind") == "weather"
                                            else s["watercourse"],
            "official_status": "Closed" if s["closed"] else "Active",
            "catalogue": "Available" if s["catalog_available"] else "Unavailable",
            "measurements": s["measurements"] or "None offered / not verified",
            "downloaded_measurements": "\n".join(
                f"{measurement_label(series)}: "
                + (f"{series['first_day']} → {series['last_day']}"
                   if series["first_day"] else "Not downloaded")
                for series in s.get("downloaded_measurements", [])
            ) or "None downloaded",
            "measurement_completeness": "\n".join(
                f"{measurement_label(series)}: "
                + (f"{series['expected_values']:,} expected · "
                   f"{series['missing_values']:,} missing ({series['missing_percentage']:.1f}%)"
                   if series["expected_values"] is not None else "Not downloaded")
                for series in s.get("downloaded_measurements", [])
            ) or "None downloaded",
            "last_success": s["last_success"] or "—",
        } for s in stations]
        saved = sorted(f"{s['river_id']}:{s['id']}" for s in stations if s["sync_enabled"])
        ids = [row["id"] for row in rows]
        return rows, saved, [i for i, sid in enumerate(ids) if sid in saved]

    @app.callback(Output("selection-status", "children"),
                  Input("sync-stations-table", "selected_row_ids"),
                  State("stations-data", "data"),
                  State("river-selector", "value"),
                  State("sync-stations-table", "data"),
                  prevent_initial_call=True)
    def save_selection(selected, stations, river, table_rows):
        return save_table_selection(selected, stations, river, table_rows, "water")

    @app.callback(Output("weather-selection-status", "children"),
                  Input("weather-stations-table", "selected_row_ids"),
                  State("stations-data", "data"), State("river-selector", "value"),
                  State("weather-stations-table", "data"), prevent_initial_call=True)
    def save_weather_selection(selected, stations, river, table_rows):
        return save_table_selection(selected, stations, river, table_rows, "weather")

    def save_table_selection(selected, stations, river, table_rows, kind):
        if not stations or any(s["river_id"] != river for s in stations):
            return no_update
        # Empty old selections have no namespace of their own. Verify the table
        # has caught up as well before accepting an uncheck-all event.
        expected = {f"{river}:{s['id']}" for s in stations if s.get("kind", "water") == kind}
        if {row["id"] for row in table_rows} != expected:
            return no_update
        ids = selected_station_ids(selected, river)
        if ids is None:
            return no_update
        if not set(ids) <= {s["id"] for s in stations if s.get("kind", "water") == kind}:
            return no_update
        scoped = {s["id"] for s in stations if s.get("kind", "water") == kind}
        if set(ids) == set(database.enabled_ids(river)) & scoped:
            return no_update
        try:
            manager.apply_selection(ids, river, kind=kind)
            return ""
        except Exception as exc:
            return f"Could not save selection: {exc}. Wait for the current operation and retry."

    @app.callback(Output("station-map", "figure"),
                  Input("stations-data", "data"), Input("sync-stations-table", "selected_row_ids"),
                  Input("river-selector", "value"),
                  Input("weather-stations-table", "selected_row_ids"),
                  Input("selection-status", "children"), Input("weather-selection-status", "children"))
    def update_map(stations, selected, river, weather_selected=None, _water_status=None, _weather_status=None):
        stations = [s for s in stations if s["river_id"] == river]
        # Render the saved selection, never an invalid or rejected checkbox edit.
        return station_map(stations, database.enabled_ids(river), river)

    @app.callback(Output("chart-dates", "start_date"), Output("chart-dates", "end_date"),
                  Input("latest-discharge-date", "data"))
    def latest_range(latest):
        latest = latest["latest"]
        if not latest:
            return None, None
        return (date.fromisoformat(latest) - timedelta(days=364)).isoformat(), latest

    @app.callback(Output("discharge-chart", "figure"), Output("coverage-label", "children"),
                  Input("sync-stations-table", "selected_row_ids"), Input("parameter-selector", "value"),
                  Input("chart-dates", "start_date"), Input("chart-dates", "end_date"),
                  Input("latest-discharge-date", "data"), Input("stations-data", "data"),
                  Input("river-selector", "value"),
                  Input("weather-stations-table", "selected_row_ids"),
                  Input("selection-status", "children"), Input("weather-selection-status", "children"))
    def update_chart(selected, parameter, start, end, latest, _stations, river, weather_selected=None,
                     _water_status=None, _weather_status=None):
        latest = latest["latest"] if latest["river"] == river else None
        rows = database.chart_series(database.enabled_ids(river), parameter, start, end, river)
        label = f"Default range ends at latest stored discharge date (or weather if none): {latest}." if latest else (
            "No measurements stored yet; the default range is set after the first successful sync.")
        return chart(rows, parameter, start, end), label

    register_preparation_callbacks(app, database)
    weather.register_callbacks(app, database)
    return app


def selected_station_ids(selected, river):
    """Namespaced row IDs prevent stale checkbox callbacks crossing rivers."""
    prefix = f"{river}:"
    if any(not value.startswith(prefix) for value in (selected or [])):
        return None
    return sorted(value[len(prefix):] for value in (selected or []))


def weather_description(station):
    metadata = json.loads(station["metadata"])
    group = metadata.get("group_id")
    history = ("Combined history" if metadata.get("type") == "COMBINED" else
               f"Component of {group}" if group is not None else "Individual station")
    return f"{history} · {metadata.get('altitude', '—')} m"

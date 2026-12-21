"""Historical measurements UI with a single saved station selection."""

from datetime import date, timedelta
from uuid import uuid4

from dash import Dash, Input, Output, State, ctx, dash_table, dcc, html, no_update

from flowmorrow import __version__
from flowmorrow.app.views import PARAMETERS, chart, station_map
from flowmorrow.storage.database import Database
from flowmorrow.sync import SyncManager


def create_app(database=None, sync_manager=None) -> Dash:
    """Create the viewer; discovery begins on the first browser visit, not import."""
    database = database or Database()
    manager = sync_manager or SyncManager(database)
    app = Dash(__name__, title="Flowmorrow", update_title=None)
    app.flowmorrow_database = database
    app.flowmorrow_sync = manager
    start, end = database.default_range()
    app.layout = html.Div([
        html.Header([
            html.H1([
                "Flowmorrow",
                html.Span(f"v{__version__.removesuffix('.0')}", className="app-version",
                          title=f"Version {__version__}"),
            ], className="app-name"),
            html.Div([
                dcc.Dropdown(id="river-selector", options=[{"label": "Gail", "value": "gail"}],
                             value="gail", clearable=False, placeholder="Select a river"),
            ], className="river-selector"),
        ], className="app-header"),
        dcc.Tabs(id="main-tabs", value="historical", children=[
            dcc.Tab(label="Historical Measurements", value="historical", children=[
                html.Main([
                    html.Section([
                        html.P("Find available eHYD stations within the selected river's catchment area, "
                               "including tributaries and lake gauges, and check which historical "
                               "measurements each station offers. Stations appear in the table unchecked; "
                               "no measurement data is downloaded. After confirmation, reloading replaces "
                               "the existing catalogue and clears this river's stored data, selections "
                               "and previous log.", className="reload-description"),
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
                        html.H2("Stations in the Catchment area"),
                        html.P("Check stations to select them for syncing and the chart. "
                                "All new stations start unchecked. Choices are saved automatically. "
                                "Unchecking hides a station and excludes it from syncing, keeping its data. "
                                "Officially closed stations can be selected manually.",
                                className="reload-description"),
                        html.Div([
                            html.Button("Sync measurements", id="sync-button", n_clicks=0),
                            html.Button("Clear data", id="clear-data", n_clicks=0,
                                        className="danger"),
                        ], className="button-row"),
                        html.Div(id="action-status", role="status"),
                        html.Div(id="selection-status", role="status"),
                        dash_table.DataTable(
                            id="sync-stations-table",
                            columns=[
                                {"name": "Station", "id": "name"},
                                {"name": "HZB ID", "id": "id"},
                                {"name": "Watercourse", "id": "watercourse"},
                                {"name": "Official status", "id": "official_status"},
                                {"name": "Catalogue", "id": "catalogue"},
                                {"name": "Available measurements", "id": "measurements"},
                                {"name": "Stored discharge coverage", "id": "coverage"},
                                {"name": "Stored rows", "id": "stored_rows", "type": "numeric"},
                                {"name": "Last successful sync (UTC)", "id": "last_success"},
                            ],
                            data=[], row_selectable="multi", selected_row_ids=[], selected_rows=[],
                            sort_action="native", page_action="none", cell_selectable=False,
                            style_table={"overflowX": "auto"},
                            style_cell={"textAlign": "left", "fontFamily": "inherit",
                                        "fontSize": 12, "padding": "9px", "whiteSpace": "normal",
                                        "height": "auto", "minWidth": "90px", "maxWidth": "260px"},
                            style_header={"fontWeight": "600", "backgroundColor": "#edf3f6"},
                        ),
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
                        html.P("Green: selected. Red: excluded. Select stations in the table above.",
                               className="muted"),
                        dcc.Graph(id="station-map", figure=station_map([], [])),
                        html.P("Station data: eHYD / BMLUK. Catchment: NGP 2021, "
                               "BMLUK / Umweltbundesamt (CC BY 4.0). "
                               "Map: © OpenStreetMap contributors.",
                               className="muted attribution"),
                    ], className="panel"),
                    html.Section([
                        html.H2("Chart viewer"),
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
                                html.Button("Latest 365 days", id="latest-range", n_clicks=0,
                                            className="secondary"),
                            ]),
                        ], className="chart-controls"),
                        html.P(id="coverage-label", className="muted"),
                        dcc.Graph(id="discharge-chart", figure=chart([], "discharge", start, end)),
                        html.P("Monthly temperature is labelled monthly. Gaps are not interpolated. "
                               "Water levels may reflect historical gauge-datum changes.",
                               className="muted"),
                    ], className="panel"),
                    html.Section([
                        html.H2("Sync history"),
                        html.Div(id="sync-history"),
                    ], className="panel history-panel"),
                ], className="content-grid"),
            ]),
        ]),
        dcc.Store(id="sync-request"),
        dcc.Store(id="pending-action"),
        dcc.Store(id="discovery-log-run"),
        dcc.Store(id="stations-data", data=[]),
        dcc.Store(id="latest-discharge-date", data=end),
        dcc.ConfirmDialog(id="data-confirm"),
        dcc.Interval(id="sync-poll", interval=2000, n_intervals=0),
    ], className="app-shell")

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
        Output("sync-request", "data"), Output("action-status", "children"),
        Output("data-confirm", "displayed"), Output("data-confirm", "message"),
        Output("pending-action", "data"),
        Input("river-selector", "value"), Input("refresh-stations", "n_clicks"),
        Input("sync-button", "n_clicks"),
        Input("clear-data", "n_clicks"), Input("data-confirm", "submit_n_clicks"),
        Input("data-confirm", "cancel_n_clicks"),
        State("pending-action", "data"),
    )
    def actions(river, _refresh, _sync, _clear, _submit, _cancel, pending):
        trigger = ctx.triggered_id
        token = uuid4().hex
        try:
            if trigger in (None, "river-selector"):
                manager.start_discovery(automatic=True)
                return token, "", False, "", None
            if trigger == "refresh-stations":
                return (no_update, "", True,
                        "Delete ALL data, CSVs, station selections and logs for the selected river "
                        "and reload available stations? This cannot be undone, even if discovery fails.",
                        {"kind": "reload", "river": river})
            elif trigger == "sync-button":
                accepted = manager.start()
                message = "Sync started for saved selections." if accepted else "Another operation is running."
            elif trigger == "clear-data":
                return (no_update, "", True,
                        "Delete ALL stored observations, downloaded CSVs and measurement sync history? "
                        "Station metadata and saved sync selections will be retained.",
                        {"kind": "clear"})
            elif trigger == "data-confirm":
                if ctx.triggered[0]["prop_id"].endswith("cancel_n_clicks") or not pending:
                    return no_update, "Cancelled. Saved data and selections are unchanged.", False, "", None
                if pending["kind"] == "clear":
                    manager.clear_data()
                    message = "All measurements, CSVs and sync history cleared. Station selections retained."
                elif pending["kind"] == "reload":
                    accepted = manager.reload_stations(pending["river"])
                    message = ("Data and logs cleared; reloading available stations…"
                               if accepted else "Another operation is running. Nothing was deleted.")
            else:
                return (no_update,) * 5
            return token, message, False, "", None
        except Exception as exc:
            return token, f"Could not complete operation: {exc}", False, "", None

    @app.callback(
        Output("stations-data", "data"),
        Output("sync-status", "children"), Output("sync-button", "disabled"),
        Output("latest-discharge-date", "data"), Output("sync-history", "children"),
        Output("sync-details", "children"), Output("discovery-status", "children"),
        Output("refresh-stations", "disabled"),
        Output("clear-data", "disabled"),
        Output("sync-stations-table", "row_selectable"),
        Output("discovery-log", "children"), Output("discovery-log-panel", "open"),
        Output("discovery-log-panel", "hidden"),
        Output("discovery-log-panel", "key"),
        Output("discovery-log-run", "data"),
        Input("sync-poll", "n_intervals"), Input("sync-request", "data"),
        State("stations-data", "data"), State("latest-discharge-date", "data"),
        State("discovery-log-run", "data"),
        State("refresh-stations", "n_clicks"),
    )
    def refresh(_ticks, _request, previous_stations, previous_latest, previous_discovery,
                reload_clicks):
        stations = database.stations()
        for station in stations:
            for key in ("first_discharge", "last_discharge"):
                if station[key] is not None:
                    station[key] = station[key].isoformat()
        runs = database.query("SELECT * FROM sync_runs ORDER BY started_at DESC LIMIT 20")
        latest = runs[0] if runs else None
        busy = manager.busy
        status = f"{latest['status'].capitalize()}: {latest['message']}" if latest else (
            "No measurement sync yet. Select stations, then sync measurements.")
        history = html.Table([
            html.Thead(html.Tr([html.Th(x) for x in ("Started (UTC)", "Result", "Summary")])),
            html.Tbody([html.Tr([html.Td(r["started_at"][:19]), html.Td(r["status"]),
                                 html.Td(r["message"])]) for r in runs]),
        ]) if runs else html.P("No sync history yet.", className="muted")
        items = database.query("""
            SELECT s.name, i.* FROM sync_items i LEFT JOIN stations s ON s.id=i.station_id
            WHERE run_id=? ORDER BY started_at
        """, [latest["id"]]) if latest else []
        details = "\n".join(
            f"{i['started_at'][:19]} UTC  {i['name'] or i['station_id']} / "
            f"{i['series_id'] or 'catalogue'}: {i['status']}; "
            f"{i['inserted']} new; {i['updated']} revised"
            + (f"; Error: {i['error']}" if i["error"] else "")
            for i in items
        )
        discovery = database.query("SELECT * FROM discovery_runs ORDER BY started_at DESC LIMIT 1")
        discovery_status = (f"Discovery {discovery[0]['status']}: {discovery[0]['message']}"
                            if discovery else "Station catalogue not yet discovered.")
        discovery_id = discovery[0]["id"] if discovery else None
        events = database.query("""
            SELECT created_at, message FROM discovery_events
            WHERE run_id=? ORDER BY created_at, rowid
        """, [discovery_id]) if discovery_id else []
        log = "\n".join(f"{e['created_at'][:19]} UTC  {e['message']}" for e in events)
        latest_date = database.default_range()[1]
        changed = stations != previous_stations
        open_log = bool(reload_clicks and discovery_id and discovery_id != previous_discovery)
        # A new key reopens native <details> even if the user collapsed the
        # previous run without changing React's last rendered `open` property.
        return (stations if changed else no_update,
                status, busy or not database.selected_stations(),
                latest_date if latest_date != previous_latest else no_update,
                history, details, discovery_status, busy, busy, False if busy else "multi",
                log,
                True if open_log else no_update,
                not bool(events),
                discovery_id if open_log else no_update,
                discovery_id)

    @app.callback(
        Output("sync-stations-table", "data"), Output("sync-stations-table", "selected_row_ids"),
        Output("sync-stations-table", "selected_rows"),
        Input("stations-data", "data"),
    )
    def station_table(stations):
        rows = [{
            "id": s["id"], "name": s["name"], "watercourse": s["watercourse"],
            "official_status": "Closed" if s["closed"] else "Active",
            "catalogue": "Available" if s["catalog_available"] else "Unavailable",
            "measurements": s["measurements"] or "None offered / not verified",
            "coverage": f"{s['first_discharge'] or '—'} → {s['last_discharge'] or '—'}",
            "stored_rows": s["stored_rows"], "last_success": s["last_success"] or "—",
        } for s in stations]
        saved = sorted(s["id"] for s in stations if s["sync_enabled"])
        ids = [s["id"] for s in stations]
        return rows, saved, [i for i, sid in enumerate(ids) if sid in saved]

    @app.callback(Output("selection-status", "children"),
                  Input("sync-stations-table", "selected_row_ids"),
                  State("stations-data", "data"),
                  prevent_initial_call=True)
    def save_selection(selected, stations):
        if not stations:
            return no_update
        selected = sorted(selected or [])
        if selected == database.enabled_ids():
            return no_update
        try:
            manager.apply_selection(selected)
            return ""
        except Exception as exc:
            return f"Could not save selection: {exc}. Wait for the current operation and retry."

    @app.callback(Output("station-map", "figure"),
                  Input("stations-data", "data"), Input("sync-stations-table", "selected_row_ids"))
    def update_map(stations, selected):
        return station_map(stations, selected or [])

    @app.callback(Output("chart-dates", "start_date"), Output("chart-dates", "end_date"),
                  Input("latest-discharge-date", "data"), Input("latest-range", "n_clicks"))
    def latest_range(latest, _clicks):
        if not latest:
            return None, None
        return (date.fromisoformat(latest) - timedelta(days=364)).isoformat(), latest

    @app.callback(Output("discharge-chart", "figure"), Output("coverage-label", "children"),
                  Input("sync-stations-table", "selected_row_ids"), Input("parameter-selector", "value"),
                  Input("chart-dates", "start_date"), Input("chart-dates", "end_date"),
                  Input("latest-discharge-date", "data"), Input("stations-data", "data"))
    def update_chart(selected, parameter, start, end, latest, _stations):
        rows = database.chart_series(selected or [], parameter, start, end)
        label = f"Latest stored discharge date: {latest}." if latest else (
            "No discharge stored yet; the default range is set after the first successful sync.")
        return chart(rows, parameter, start, end), label

    return app

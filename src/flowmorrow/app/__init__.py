"""Catchment discovery, saved model workflows and weather forecasts."""

from uuid import uuid4

from dash import Dash, Input, Output, State, ctx, dcc, html, no_update

from flowmorrow import __version__
from flowmorrow.app import catchment_area, chart_viewer, weather, lamah_import, preparation, training
from flowmorrow.lamah_import import LamaHImportManager
from flowmorrow.app.views import station_map
from flowmorrow.storage.database import Database
from flowmorrow.storage.catchments import load_boundary
from flowmorrow.storage.lamah import load_selected_basins
from flowmorrow.sync import DiscoveryManager
from flowmorrow.rivers import RIVERS, get_river


def model_placeholder(title):
    """Keep the original model layouts dormant until the LamaH workflow is ready."""
    return html.Section([
        html.H2(title),
        html.P("Not available yet. Model workflows will return after LamaH data integration."),
    ], className="panel", id=f"model-{title.lower()}-placeholder")


def create_app(database=None, discovery_manager=None) -> Dash:
    """Discovery begins on the first browser visit, not application import."""
    database = database or Database()
    manager = discovery_manager or DiscoveryManager(database)

    def cached_station_map(stations, selected, river="gail"):
        boundary = load_boundary(database.directory, river)
        def saved_basins(basin_type):
            try:
                return load_selected_basins(database.directory, river, selected, basin_type)
            except (OSError, ValueError, KeyError, TypeError):
                return None

        return station_map(stations, selected, river, boundary=boundary,
                           basins=saved_basins("B"), basins_a=saved_basins("A"))

    app = Dash(__name__, title="flowmorrow", update_title=None)
    app.flowmorrow_database = database
    app.flowmorrow_discovery = manager
    app.flowmorrow_lamah_import = LamaHImportManager(database)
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
                               "data-busy": "false", "data-preparing": "false",
                                "data-training": "false", "data-importing": "false"}),
            html.Div([
                dcc.Dropdown(id="river-selector", options=[
                    {"label": r.label, "value": r.id} for r in RIVERS.values()],
                             value="gail", clearable=False, placeholder="Select a river"),
            ], className="river-selector"),
        ], className="app-header"),
        dcc.Tabs(id="main-tabs", value="historical", mobile_breakpoint=0, children=[
            dcc.Tab(label="Historical Measurements", value="historical", children=[
                dcc.Tabs(id="historical-tabs", value="catchment-area", mobile_breakpoint=0,
                         parent_className="model-subtabs", children=[
                    dcc.Tab(label="Catchment Area", value="catchment-area",
                            children=[catchment_area.layout()],
                            className="model-subtab", selected_className="model-subtab--selected"),
                    dcc.Tab(label="Chart Viewer", value="chart-viewer",
                            children=[chart_viewer.layout()],
                            className="model-subtab", selected_className="model-subtab--selected"),
                ]),
            ]),
            dcc.Tab(label="Model", value="model", children=[
                dcc.Tabs(id="model-tabs", value="preparation", mobile_breakpoint=0,
                         parent_className="model-subtabs", children=[
                    dcc.Tab(label="Preparation", value="preparation", children=[preparation.layout()],
                            className="model-subtab", selected_className="model-subtab--selected"),
                    dcc.Tab(label="Training", value="training", children=[training.layout()],
                            className="model-subtab", selected_className="model-subtab--selected"),
                    dcc.Tab(label="Evaluation", value="evaluation", children=[model_placeholder("Evaluation")],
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
        dcc.Store(id="discovery-request"),
        dcc.Store(id="forecast-result"),
        dcc.Store(id="pending-action"),
        dcc.Store(id="discovery-log-run"),
        dcc.Store(id="stations-data", data=[]),
        # Background preparation must keep reporting after its tab is unmounted.
        dcc.Store(id="preparation-request"),
        dcc.Store(id="preparation-state"),
        dcc.Interval(id="preparation-poll", interval=700, disabled=True),
        dcc.Store(id="training-request"),
        dcc.Store(id="training-state"),
        dcc.Interval(id="training-poll", interval=1000, disabled=True),
        dcc.ConfirmDialog(id="data-confirm"),
        dcc.Interval(id="discovery-poll", interval=2000, n_intervals=0, disabled=True),
    ], className="app-shell")

    @app.callback(
        Output("discovery-request", "data"),
        Output("data-confirm", "displayed"), Output("data-confirm", "message"),
        Output("pending-action", "data"),
        Output("catchment-area-action-status", "children"),
        Input("river-selector", "value"),
        Input("catchment-area-refresh-stations", "n_clicks"),
        Input("data-confirm", "submit_n_clicks"),
        Input("data-confirm", "cancel_n_clicks"),
        State("pending-action", "data"),
    )
    def actions(river, _refresh, _submit, _cancel, pending):
        trigger = ctx.triggered_id
        token = {"river": river, "token": uuid4().hex}
        try:
            config = get_river(river)
            if trigger in (None, "river-selector"):
                manager.start_discovery(river, automatic=True)
            elif trigger == "catchment-area-refresh-stations":
                return (no_update, True,
                        f"Refresh {config.label}'s station catalogue and catchment boundary? "
                        "Matching selections and stored data will be retained.",
                        {"river": river}, "")
            elif trigger == "data-confirm":
                if ctx.triggered[0]["prop_id"].endswith("cancel_n_clicks") or not pending:
                    return no_update, False, "", None, ""
                manager.reload_stations(pending["river"])
            else:
                return (no_update,) * 5
            return token, False, "", None, ""
        except Exception as exc:
            return token, False, "", None, f"Could not complete discovery: {exc}"

    @app.callback(
        Output("stations-data", "data"),
        Output("catchment-area-refresh-stations", "disabled"),
        Output("catchment-area-discovery-status", "children"),
        Output("catchment-area-discovery-log", "children"),
        Output("catchment-area-discovery-log-panel", "open"),
        Output("catchment-area-discovery-log-panel", "hidden"),
        Output("catchment-area-discovery-log-panel", "key"),
        Output("discovery-log-run", "data"),
        Output("global-activity", "data-busy"),
        Output("discovery-poll", "disabled"),
        Input("discovery-poll", "n_intervals"),
        Input("discovery-request", "data"),
        Input("river-selector", "value"),
        State("stations-data", "data"),
        State("discovery-log-run", "data"),
        State("catchment-area-refresh-stations", "n_clicks"),
    )
    def refresh(_ticks, request, river, previous_stations, previous_run, reload_clicks):
        # Retry automatic startup when another river's worker releases the guard.
        if request and request.get("river") == river:
            manager.start_discovery(river, automatic=True)
        busy = manager.busy
        stations = database.catchment_stations(river)
        runs = database.query(
            "SELECT * FROM discovery_runs WHERE river_id=? ORDER BY started_at DESC LIMIT 1", [river])
        run = runs[0] if runs else None
        run_id = run["id"] if run else None
        events = database.query("""
            SELECT created_at, message FROM discovery_events
            WHERE run_id=? ORDER BY created_at, rowid
        """, [run_id]) if run else []
        log = "\n".join(f"{e['created_at'][:19]} UTC  {e['message']}" for e in events)
        status = (f"Discovery {run['status']}: {run['message']}" if run
                  else "Station catalogue not yet discovered.")
        # Set the initial state for a new run only; polling must respect manual toggles.
        log_open = bool(reload_clicks and run_id) if run_id != previous_run else no_update
        return (
            stations if stations != previous_stations else no_update, busy, status, log,
            log_open, not bool(events),
            run_id or "no-discovery", run_id, "true" if busy else "false", not busy,
        )

    catchment_area.register_callbacks(app, database, cached_station_map)
    chart_viewer.register_callbacks(app, database)
    weather.register_callbacks(app, database)
    lamah_import.register_callbacks(app, app.flowmorrow_lamah_import)
    preparation.register_callbacks(app, database)
    training.register_callbacks(app, database)
    return app

"""LamaH B action card; parsing and persistence live outside Dash callbacks."""

from dash import Input, Output, State, dcc, html


def layout():
    return html.Section([
        html.H2("LamaH B Measurements"),
        html.P(
            "Import local hourly discharge (including quality flags) and all 15 ERA5-Land "
            "weather variables for incremental B basins. Includes all exactly matched water "
            "stations in the selected river, even unchecked ones. Basin weather is reanalysis, "
            "not weather-station observations or forecasts. Successful imports replace those "
            "gauges' inputs; failures keep existing data. Selections and prepared snapshots "
            "are unchanged.",
            className="reload-description"),
        html.Div([
            html.Button("Import LamaH B Measurements", id="lamah-import-button",
                        n_clicks=0, className="reload-button"),
            html.Details([
                html.Summary("Import log"),
                html.Pre(id="lamah-import-log", role="log", className="log-output",
                         **{"aria-live": "polite"}),
            ], id="lamah-import-log-panel", className="log-panel", open=False),
        ], className="lamah-actions-grid"),
        dcc.Store(id="lamah-import-request"),
        dcc.Store(id="lamah-import-result"),
        dcc.Interval(id="lamah-import-poll", interval=1000, disabled=True),
    ], className="panel reload-panel lamah-import-panel")


def register_callbacks(app, manager):
    @app.callback(
        Output("lamah-import-request", "data"),
        Input("lamah-import-button", "n_clicks"),
        State("river-selector", "value"),
        prevent_initial_call=True,
    )
    def start(_clicks, river):
        try:
            return {"river": river, "id": manager.start(river)}
        except Exception as exc:
            return {"river": river, "error": str(exc)}

    @app.callback(
        Output("lamah-import-log", "children"),
        Output("lamah-import-button", "disabled"),
        Output("lamah-import-poll", "disabled"),
        Output("lamah-import-result", "data"),
        Output("global-activity", "data-importing"),
        Input("lamah-import-poll", "n_intervals"),
        Input("lamah-import-request", "data"),
        Input("river-selector", "value"),
    )
    def refresh(_ticks, request, river):
        state = manager.snapshot(river)
        run = state["run"]
        log = (f"Import {run['status']}\n{run['log']}" if run
               else "No LamaH measurements imported for this river.")
        if request and request.get("river") == river and request.get("error"):
            log = request["error"] + "\n" + log
        result = {"river": river, "id": run["id"], "status": run["status"]} if run else None
        return log, state["busy"], not state["busy"], result, str(state["busy"]).lower()

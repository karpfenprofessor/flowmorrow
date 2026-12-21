"""Measurement selection and an observable local preparation workflow."""

from dash import Input, Output, State, ctx, dash_table, dcc, html, no_update

from flowmorrow.app.views import PARAMETERS
from flowmorrow.preparation import PreparationManager, STEPS, common_range
from flowmorrow.rivers import get_river


MEASUREMENT_CATEGORIES = {
    "water": ("discharge", "water_level", "water_temperature"),
    "weather": ("precipitation", "air_temperature", "air_temperature_min",
                "air_temperature_max", "snow_depth", "fresh_snow"),
}


def layout():
    columns = [
        ("Station", "name"), ("Station ID", "station_id"), ("Measurement", "measurement"),
        ("Unit", "unit"), ("Frequency", "frequency"), ("Available from", "first_day"),
        ("Available to", "last_day"), ("Valid readings", "valid_count"),
        ("Missing days", "missing_count"), ("Missing (%)", "missing_percentage"),
    ]
    return html.Div([
        html.Div([
            html.Div("MODEL / DATA PIPELINE", className="prep-eyebrow"),
            html.H2("Prepare your inputs"),
            html.P("Choose the measurements you need. We’ll align their shared history "
                   "and save a local dataset for this river.", className="muted"),
        ], className="prep-heading"),
        html.Section([
            html.Div([
                html.Span("01", className="prep-section-number"),
                html.Div([html.H3("Select measurements"),
                          html.P("Daily measurements from stations checked in Historical Measurements. "
                                 "Use the category filters to narrow the list; filtering does not "
                                 "uncheck selected rows.", className="muted")]),
            ], className="prep-section-heading"),
            html.Div([
                html.Div([
                    html.Label(f"{kind.capitalize()} measurements",
                               htmlFor=f"preparation-{kind}-categories"),
                    dcc.Dropdown(
                        id=f"preparation-{kind}-categories", multi=True, value=[],
                        options=[{"label": PARAMETERS[parameter][0], "value": parameter}
                                 for parameter in parameters],
                        placeholder=f"Choose {kind} measurement categories",
                    ),
                ]) for kind, parameters in MEASUREMENT_CATEGORIES.items()
            ], className="prep-category-filters"),
            html.P("No categories selected shows all measurements. Otherwise, rows matching "
                   "any selected water or weather category are shown. Hidden checked rows "
                   "stay selected and are included in preparation.",
                   className="muted prep-filter-note"),
            html.Div(id="preparation-table-empty", className="muted"),
            dash_table.DataTable(
                id="preparation-measurements",
                columns=[{"name": name, "id": key,
                          "type": "numeric" if key in (
                              "valid_count", "missing_count", "missing_percentage") else "text"}
                         for name, key in columns],
                data=[], selected_row_ids=[], selected_rows=[], row_selectable="multi",
                filter_action="none", sort_action="native", page_action="none",
                cell_selectable=False,
                style_table={"overflowX": "auto"},
                style_cell={"textAlign": "left", "fontFamily": "inherit", "fontSize": 12,
                            "padding": "9px", "whiteSpace": "normal", "height": "auto",
                            "minWidth": "90px", "maxWidth": "260px"},
                style_header={"fontWeight": "600", "backgroundColor": "#edf3f6"},
                style_cell_conditional=[
                    {"if": {"column_id": column}, "width": width,
                     "minWidth": minimum, "maxWidth": maximum, **extra}
                    for column, width, minimum, maximum, extra in [
                        ("name", "180px", "150px", "260px", {}),
                        ("station_id", "100px", "90px", "130px", {}),
                        ("measurement", "240px", "220px", "360px", {}),
                        ("unit", "70px", "60px", "90px", {}),
                        ("frequency", "90px", "80px", "110px", {}),
                        ("first_day", "120px", "120px", "140px", {"whiteSpace": "nowrap"}),
                        ("last_day", "120px", "120px", "140px", {"whiteSpace": "nowrap"}),
                        ("valid_count", "130px", "130px", "150px", {}),
                        ("missing_count", "110px", "100px", "130px", {}),
                        ("missing_percentage", "105px", "100px", "130px", {}),
                    ]
                ],
                style_data_conditional=[
                    {"if": {"state": "selected"}, "backgroundColor": "#e9f5f3",
                     "border": "1px solid #c8e3df"},
                ],
            ),
            html.P("From–to dates and missing counts describe stored valid readings within each "
                   "measurement’s own range. Empty dates mean no valid readings have been downloaded. "
                   "Monthly series are excluded. Values are not filtered by quality flags.",
                   className="muted prep-table-note"),
        ], className="panel prep-inputs"),
        html.Div([
            html.Section([
                html.Div([
                    html.Span("02", className="prep-section-number"),
                    html.Div([html.H3("Run preparation"),
                              html.P("One shared calendar. No filling or interpolation.",
                                     className="muted")]),
                ], className="prep-section-heading"),
                html.Div(id="preparation-selection-summary", className="prep-selection-summary"),
                html.Div([
                    html.Button("Start preparation", id="preparation-start", disabled=True,
                                n_clicks=0, className="prep-start"),
                    html.Span(id="preparation-run-status", className="prep-run-status"),
                ], className="prep-run-actions"),
                html.Div(id="preparation-start-error", role="alert", className="prep-error"),
                html.Progress(id="preparation-progress", value=0, max=3,
                              **{"aria-label": "Preparation progress"}),
                html.Ol(id="preparation-steps", children=step_cards(),
                        className="prep-steps", **{"aria-live": "polite"}),
                html.Details([
                    html.Summary("Run activity"),
                    html.Div(id="preparation-events", children="No run started yet."),
                ], className="prep-events"),
            ], className="panel prep-runner"),
            html.Section([
                html.Div("CURRENT DATASET", className="prep-eyebrow"),
                html.H3("Saved preparation"),
                html.Div(id="preparation-result", children=saved_view(None)),
                html.P("A successful run replaces only this river’s preparation. Original "
                       "measurements stay untouched. Failed runs keep the previous dataset.",
                       className="muted"),
            ], className="panel prep-saved"),
        ], className="prep-workspace"),
        dcc.Store(id="preparation-request"),
        dcc.Interval(id="preparation-poll", interval=400, n_intervals=0, disabled=True),
    ], className="preparation-panel")


def table_rows(measurements, river):
    return [{**row, "series_id": row["id"], "id": f"{river}:{row['id']}",
             "measurement": PARAMETERS.get(row["parameter"], (row["parameter"], ""))[0],
             "missing_percentage": (round(row["missing_percentage"], 2)
                                    if row["missing_percentage"] is not None else None)}
            for row in measurements]


def filter_measurements(rows, water, weather):
    water, weather = set(water or []), set(weather or [])
    if not water and not weather:
        return rows
    return [row for row in rows
            if row["parameter"] in (water if row["kind"] == "water" else weather)]


def retained_selection(rows, previous_rows, selected, context, river, selection_changed):
    """Keep checked hidden inputs; only a checkbox edit changes visible selections."""
    same_river = bool(context and context["river"] == river)
    chosen = set(context.get("selected_ids", [])) if same_river else set()
    if same_river and selection_changed:
        visible_ids = {row["id"] for row in previous_rows or []}
        chosen = (chosen - visible_ids) | (set(selected or []) & visible_ids)
    return [row["id"] for row in rows if row["id"] in chosen]


def selected_inputs(rows, selected, context, river):
    if not context or context["river"] != river:
        raise ValueError("Select measurements for the current river.")
    by_id = {row["id"]: row for row in rows or []}
    if any(sid not in by_id or not sid.startswith(f"{river}:") for sid in selected or []):
        raise ValueError("The station selection changed. Choose your measurement rows again.")
    return [by_id[sid]["series_id"] for sid in selected or []]


def selection_preview(rows, selected, context, river):
    try:
        ids = selected_inputs(rows, selected, context, river)
        measurements = [{**row, "id": row["series_id"]} for row in rows or []]
        start, end = common_range(measurements, ids)
        return ids, html.Div([
            html.Strong(f"{len(ids)} measurements selected"),
            html.Div(f"{start} → {end}", className="prep-date-range"),
            html.Span(f"{(end - start).days + 1:,} shared calendar days · missing values stay null",
                      className="muted"),
        ])
    except ValueError as exc:
        return [], html.Div(str(exc), className="muted")


def step_cards(run=None):
    steps = run["steps"] if run else [
        {"id": sid, "title": title, "status": "pending", "message": description}
        for sid, title, description in STEPS]
    labels = {"pending": "Waiting", "running": "Running", "completed": "Done", "failed": "Failed"}
    return [html.Li([
        html.Span("✓" if step["status"] == "completed" else
                  "!" if step["status"] == "failed" else f"{index:02}",
                  className="prep-step-icon", **{"aria-hidden": "true"}),
        html.Div([
            html.Div([html.Strong(step["title"]),
                      html.Span(labels[step["status"]], className="prep-step-status")],
                     className="prep-step-title"),
            html.P(step["message"], className="muted"),
        ], className="prep-step-body"),
    ], className=f"prep-step prep-step--{step['status']}")
        for index, step in enumerate(steps, 1)]


def saved_view(summary):
    if not summary:
        return html.Div([
            html.Div("No dataset yet", className="prep-empty-title"),
            html.P("Select your inputs and run preparation. Your aligned dataset will appear here.",
                   className="muted"),
        ], className="prep-empty")
    return [
        html.Span("Saved · " + get_river(summary["river_id"]).label, className="prep-saved-badge"),
        html.Div(f"{summary['first_day']} → {summary['last_day']}", className="prep-date-range"),
        html.Div([
            html.Div([html.Strong(f"{summary[key]:,}"), html.Span(label)])
            for key, label in (("measurement_count", "Measurements"), ("day_count", "Days"),
                               ("row_count", "Aligned rows"), ("missing_count", "Missing values"))
        ], className="prep-metrics"),
        html.P("Saved " + summary["created_at"][:19].replace("T", " ") + " UTC", className="muted"),
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(label) for label in ("Measurement", "Valid", "Missing")])),
            html.Tbody([html.Tr([
                html.Td([html.Strong(row["station_name"]),
                         html.Div(PARAMETERS.get(row["parameter"], (row["parameter"], ""))[0],
                                  className="muted")]),
                html.Td(f"{row['valid_count']:,}"), html.Td(f"{row['missing_count']:,}"),
            ]) for row in summary["measurements"]]),
        ]), className="prep-result-table"),
    ]


def register_callbacks(app, database):
    manager = PreparationManager(database)
    app.flowmorrow_preparation = manager

    @app.callback(
        Output("preparation-measurements", "data"),
        Output("preparation-measurements", "selected_row_ids"),
        Output("preparation-measurements", "selected_rows"),
        Output("preparation-selection-context", "data"),
        Input("stations-data", "data"), Input("river-selector", "value"),
        Input("selection-status", "children"), Input("weather-selection-status", "children"),
        Input("preparation-poll", "n_intervals"),
        Input("preparation-water-categories", "value"),
        Input("preparation-weather-categories", "value"),
        Input("preparation-measurements", "selected_row_ids"),
        State("preparation-measurements", "data"),
        State("preparation-selection-context", "data"),
    )
    def refresh_inputs(_stations, river, _water, _weather, _tick, water, weather,
                       selected, previous_rows, context):
        same_river = bool(context and context["river"] == river)
        selection_changed = ctx.triggered_id == "preparation-measurements"
        filter_changed = ctx.triggered_id in (
            "preparation-water-categories", "preparation-weather-categories")
        if same_river and (manager.busy or selection_changed or filter_changed):
            rows = context.get("rows", [])
        else:
            rows = [] if manager.busy else table_rows(database.daily_measurements(river), river)
        chosen = retained_selection(rows, previous_rows, selected, context, river, selection_changed)
        current_context = {"river": river, "rows": rows, "selected_ids": chosen}
        rows = filter_measurements(rows, water, weather)
        ids = [row["id"] for row in rows if row["id"] in chosen]
        indices = [index for index, row in enumerate(rows) if row["id"] in chosen]
        return (rows if rows != previous_rows else no_update,
                ids if ids != selected else no_update, indices,
                current_context if current_context != context else no_update)

    @app.callback(
        Output("preparation-request", "data"), Output("preparation-start-error", "children"),
        Input("preparation-start", "n_clicks"),
        State("river-selector", "value"), State("preparation-measurements", "data"),
        State("preparation-measurements", "selected_row_ids"),
        State("preparation-selection-context", "data"), prevent_initial_call=True,
    )
    def start_preparation(clicks, river, rows, selected, context):
        if not clicks:
            return no_update, no_update
        try:
            ids = selected_inputs(context.get("rows", []) if context else [],
                                  context.get("selected_ids", []) if context else [], context, river)
            run_id = manager.start(ids, river)
            return {"river": river, "run_id": run_id}, ""
        except ValueError as exc:
            return no_update, str(exc)

    @app.callback(
        Output("preparation-start", "disabled"),
        Output("preparation-selection-summary", "children"),
        Output("preparation-steps", "children"), Output("preparation-progress", "value"),
        Output("preparation-run-status", "children"), Output("preparation-result", "children"),
        Output("preparation-events", "children"), Output("preparation-poll", "disabled"),
        Output("preparation-table-empty", "children"),
        Output("global-activity", "data-preparing"),
        Input("preparation-measurements", "selected_row_ids"),
        Input("preparation-measurements", "data"), Input("preparation-selection-context", "data"),
        Input("river-selector", "value"), Input("preparation-request", "data"),
        Input("preparation-poll", "n_intervals"),
    )
    def render_run(selected, rows, context, river, _request, _tick):
        all_rows = context.get("rows", []) if context else []
        chosen = context.get("selected_ids", []) if context else []
        ids, preview = selection_preview(all_rows, chosen, context, river)
        snapshot = manager.snapshot(river)
        run = snapshot["run"]
        progress = sum(step["status"] == "completed" for step in run["steps"]) if run else 0
        status = ({"running": "Running…", "success": "Complete", "failed": "Failed — safe to retry"}
                  [run["status"]] if run else
                  "Another river is preparing…" if snapshot["busy"] else "Ready when you are")
        events = [html.Div([
            html.Time(event["time"]), html.Span(event["message"]),
        ], className=f"prep-event prep-event--{event['status']}")
            for event in run["events"]] if run else "No run started yet."
        return (
            snapshot["busy"] or not ids, preview, step_cards(run), progress, status,
            saved_view(snapshot["saved"]), events, not snapshot["busy"],
            ("" if rows else "No measurements match the selected categories." if all_rows else
             "No daily measurements yet. Check stations in Historical Measurements "
             "and download their data to see coverage."),
            "true" if snapshot["busy"] else "false",
        )

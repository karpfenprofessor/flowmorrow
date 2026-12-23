"""Measurement selection and an observable local preparation workflow."""

from dash import Input, Output, State, ctx, dash_table, dcc, html, no_update

from flowmorrow.app.views import PARAMETERS, prepared_chart
from datetime import datetime, timedelta

from flowmorrow.preparation import PreparationManager, STEPS, common_range, step_count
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
        ("Missing steps", "missing_count"), ("Missing (%)", "missing_percentage"),
        ("Time basis", "time_basis"),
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
                html.Span("1", className="prep-section-number"),
                html.Div([html.H3("Measurements"),
                           html.P("Measurements at the Daily/Hourly toggle’s frequency, from stations "
                                  "checked in the matching Historical Measurements tab. "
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
                    html.Span("2", className="prep-section-number"),
                    html.Div([html.H3("Preparation"),
                              html.P("One shared calendar. Hourly weather gaps are filled where possible.",
                                     className="muted")]),
                ], className="prep-section-heading"),
                html.Div(id="preparation-selection-summary", className="prep-selection-summary"),
                html.Div([
                    html.Button("Start preparation", id="preparation-start", disabled=True,
                                n_clicks=0, className="prep-start"),
                    html.Span(id="preparation-run-status", className="prep-run-status"),
                ], className="prep-run-actions"),
                html.Div(id="preparation-start-error", role="alert", className="prep-error"),
                html.Progress(id="preparation-progress", value=0, max=len(STEPS),
                              **{"aria-label": "Preparation progress"}),
                html.Ol(id="preparation-steps", children=step_cards(),
                        className="prep-steps", **{"aria-live": "polite"}),
                html.Details([
                    html.Summary("Run activity"),
                    html.Div(id="preparation-events", children="No run started yet."),
                ], className="prep-events"),
            ], className="panel prep-runner"),
            html.Section([
                html.Div([
                    html.Span("3", className="prep-section-number"),
                    html.Div([html.H3("Current dataset"),
                              html.P("Saved preparation for the selected river.",
                                     className="muted")]),
                ], className="prep-section-heading"),
                html.Div(id="preparation-result", children=saved_view(None)),
                html.P("A successful run replaces only this river and frequency’s preparation. Original "
                       "measurements stay untouched. Failed runs keep the previous dataset.",
                       className="muted"),
            ], className="panel prep-saved"),
        ], className="prep-workspace"),
        html.Section([
            html.Div([
                html.Span("4", className="prep-section-number"),
                html.Div([html.H3("Chart viewer"),
                          html.P("View saved prepared measurements. Select weather stations for "
                                 "the left Y-axis and water stations for the right Y-axis. "
                                  "Hourly timestamps are shown in the saved time basis.",
                                  className="muted")]),
            ], className="prep-section-heading"),
            html.Div([
                html.Div([
                    html.Label(f"{side.capitalize()} Y-axis · {kind.capitalize()} stations",
                               htmlFor=f"preparation-chart-{side}"),
                    dcc.Dropdown(id=f"preparation-chart-{side}", options=[], value=[],
                                 multi=True, placeholder=f"Choose prepared {kind} stations"),
                ]) for side, kind in (("left", "weather"), ("right", "water"))
            ] + [
                html.Div([
                    html.Label("Date range (inclusive)"),
                    html.Div([
                        dcc.DatePickerRange(id="preparation-chart-dates",
                                            display_format="YYYY-MM-DD"),
                        html.Button("Reset filter", id="preparation-chart-reset-dates",
                                    n_clicks=0, className="secondary",
                                    title="Restore the full saved dataset date range"),
                    ], className="prep-date-controls"),
                ]),
            ], className="chart-controls"),
            html.P(id="preparation-chart-coverage", className="muted"),
            dcc.Graph(id="preparation-chart", figure=prepared_chart([], [], [], None, None)),
            html.P("Only saved prepared values are plotted; source downloads and input selections "
                   "do not change this snapshot. Hourly weather uses donor stations and short-gap "
                   "temperature interpolation, then zero for remaining precipitation gaps. "
                   "Other missing values stay as gaps. "
                   "All prepared measurements for selected stations are shown. Each axis uses "
                   "one shared scale; measurements with different units share that scale.",
                   className="muted"),
        ], className="panel"),
        dcc.Store(id="preparation-chart-context"),
        dcc.Store(id="preparation-request"),
        dcc.Interval(id="preparation-poll", interval=400, n_intervals=0, disabled=True),
    ], className="preparation-panel")


def table_rows(measurements, river, frequency="daily"):
    prefix = f"{river}:" if frequency == "daily" else f"{river}:hourly:"
    return [{**row, "series_id": row["id"], "id": f"{prefix}{row['id']}",
             "measurement": measurement_title(row, frequency),
             "missing_percentage": (round(row["missing_percentage"], 2)
                                    if row["missing_percentage"] is not None else None)}
            for row in measurements]


def measurement_title(row, frequency):
    title = PARAMETERS.get(row["parameter"], (row["parameter"], ""))[0]
    if frequency == "hourly":
        return title.replace("Daily mean ", "").replace("Daily ", "").capitalize()
    return title


def same_scope(context, river, frequency):
    return bool(context and context["river"] == river
                and context.get("frequency", "daily") == frequency)


def filter_measurements(rows, water, weather):
    water, weather = set(water or []), set(weather or [])
    if not water and not weather:
        return rows
    return [row for row in rows
            if row["parameter"] in (water if row["kind"] == "water" else weather)]


def retained_selection(rows, previous_rows, selected, context, river, selection_changed, frequency="daily"):
    """Keep checked hidden inputs; only a checkbox edit changes visible selections."""
    same_river = same_scope(context, river, frequency)
    chosen = set(context.get("selected_ids", [])) if same_river else set()
    if same_river and selection_changed:
        visible_ids = {row["id"] for row in previous_rows or []}
        chosen = (chosen - visible_ids) | (set(selected or []) & visible_ids)
    return [row["id"] for row in rows if row["id"] in chosen]


def selected_inputs(rows, selected, context, river, frequency="daily"):
    if not same_scope(context, river, frequency):
        raise ValueError("Select measurements for the current river and frequency.")
    by_id = {row["id"]: row for row in rows or []}
    if any(sid not in by_id or not sid.startswith(f"{river}:") for sid in selected or []):
        raise ValueError("The station selection changed. Choose your measurement rows again.")
    return [by_id[sid]["series_id"] for sid in selected or []]


def selection_preview(rows, selected, context, river, frequency="daily"):
    try:
        ids = selected_inputs(rows, selected, context, river, frequency)
        measurements = [{**row, "id": row["series_id"]} for row in rows or []]
        start, end = common_range(measurements, ids, frequency)
        unit = "hours" if frequency == "hourly" else "days"
        return ids, html.Div([
            html.Strong(f"{len(ids)} measurements selected"),
            html.Div(f"{start} → {end}", className="prep-date-range"),
            html.Span(f"{step_count(start, end, frequency):,} shared calendar {unit} · "
                      + ("hourly weather gaps filled where possible"
                         if frequency == "hourly" else "missing values stay null"),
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
        html.Span("Saved · " + get_river(summary["river_id"]).label + " · "
                  + summary["frequency"].capitalize() + " · " + summary["time_basis"],
                  className="prep-saved-badge"),
        html.Div(f"{summary['first_day']} → {summary['last_day']}", className="prep-date-range"),
        html.Div([
            html.Div([html.Strong(f"{summary[key]:,}"), html.Span(label)])
            for key, label in (("measurement_count", "Measurements"),
                               ("step_count", "Hours" if summary["frequency"] == "hourly" else "Days"),
                               ("row_count", "Aligned rows"), ("missing_count", "Missing values"))
        ], className="prep-metrics"),
        html.P("Saved " + summary["created_at"][:19].replace("T", " ") + " UTC", className="muted"),
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(label) for label in ("Measurement", "Valid", "Missing")])),
            html.Tbody([html.Tr([
                html.Td([html.Strong(row["station_name"]),
                          html.Div(measurement_title(row, summary["frequency"]),
                                  className="muted")]),
                html.Td(f"{row['valid_count']:,}"), html.Td(f"{row['missing_count']:,}"),
            ]) for row in summary["measurements"]]),
        ]), className="prep-result-table"),
    ]


def chart_station_options(measurements, kind, frequency="daily"):
    stations = {}
    for row in measurements:
        if row["kind"] != kind:
            continue
        station = stations.setdefault(row["station_id"], {
            "name": row["station_name"], "measurements": [],
        })
        title = measurement_title(row, frequency)
        station["measurements"].append(f"{title} ({row['unit']})")
    return [{
        "label": f"{station['name']} · {sid} · " + ", ".join(station["measurements"]),
        "value": sid,
    } for sid, station in stations.items()]


def chart_dates(summary, frequency, full=False):
    if not summary:
        return None, None
    start, end = summary["first_day"][:10], summary["last_day"][:10]
    if frequency == "hourly" and not full:
        start = max(start, (datetime.fromisoformat(end) - timedelta(days=30)).date().isoformat())
    return start, end


def register_callbacks(app, database):
    manager = PreparationManager(database)
    app.flowmorrow_preparation = manager
    saved_summaries = {}

    def saved_summary(river, snapshot, frequency):
        key = (river, frequency)
        if snapshot["busy"]:
            return saved_summaries.get(key, snapshot["saved"])
        summary = database.prepared_summary(river, frequency)
        saved_summaries[key] = summary
        return summary

    @app.callback(
        Output("preparation-chart-context", "data"),
        Output("preparation-chart-left", "options"),
        Output("preparation-chart-right", "options"),
        Output("preparation-chart-left", "value"),
        Output("preparation-chart-right", "value"),
        Output("preparation-chart-dates", "start_date"),
        Output("preparation-chart-dates", "end_date"),
        Output("preparation-chart-dates", "min_date_allowed"),
        Output("preparation-chart-dates", "max_date_allowed"),
        Output("preparation-chart-coverage", "children"),
        Input("river-selector", "value"), Input("preparation-request", "data"),
        Input("preparation-poll", "n_intervals"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        Input("preparation-chart-reset-dates", "n_clicks"),
        State("preparation-chart-context", "data"),
        State("preparation-chart-left", "value"),
        State("preparation-chart-right", "value"),
        Input("model-frequency-toggle", "data-frequency"),
    )
    def refresh_chart_controls(river, _request, _tick, _main_tab, _model_tab, _reset,
                               previous, left, right, frequency="daily"):
        snapshot = manager.snapshot(river, frequency)
        # The database is authoritative, including preparations saved after app startup.
        # During a run use the cache so progress never waits on the worker's DB lock.
        summary = saved_summary(river, snapshot, frequency)
        context = {"river": river, "frequency": frequency,
                   "run_id": summary["run_id"] if summary else None}
        if ctx.triggered_id == "preparation-chart-reset-dates" and context == previous:
            start, end = chart_dates(summary, frequency, full=True)
            return (no_update,) * 5 + (start, end) + (no_update,) * 3
        if context == previous and ctx.triggered_id not in ("main-tabs", "model-tabs"):
            return (no_update,) * 10
        measurements = summary["measurements"] if summary else []
        left_options = chart_station_options(measurements, "weather", frequency)
        right_options = chart_station_options(measurements, "water", frequency)
        weather_ids = {option["value"] for option in left_options}
        water_ids = {option["value"] for option in right_options}
        same_river = same_scope(previous, river, frequency)
        left = [sid for sid in left or [] if sid in weather_ids] if same_river else []
        right = [sid for sid in right or [] if sid in water_ids] if same_river else []
        start, end = chart_dates(summary, frequency)
        first, last = chart_dates(summary, frequency, full=True)
        label = (f"Saved prepared range: {summary['first_day']} → {summary['last_day']} · "
                 f"{summary['measurement_count']} measurements · {summary['time_basis']}."
                 + (" Initially showing the last 31 days; Reset filter shows all hours."
                    if frequency == "hourly" else "")
                 if summary else "No prepared dataset yet. Select inputs and run preparation.")
        return context, left_options, right_options, left, right, start, end, first, last, label

    @app.callback(
        Output("preparation-chart", "figure"),
        Input("preparation-chart-context", "data"),
        Input("preparation-chart-left", "value"), Input("preparation-chart-right", "value"),
        Input("preparation-chart-dates", "start_date"),
        Input("preparation-chart-dates", "end_date"),
        Input("river-selector", "value"), Input("preparation-poll", "n_intervals"),
        Input("preparation-chart-reset-dates", "n_clicks"),
        Input("model-frequency-toggle", "data-frequency"),
    )
    def update_prepared_chart(context, left, right, start, end, river, _tick, reset=0, frequency="daily"):
        message = None
        revision = f"{river}:{frequency}:{context.get('run_id') if context else ''}:{reset}"
        if manager.busy:
            # The worker holds the database lock; never block progress polling on a read.
            message = "Preparation is running. The saved chart will refresh when it finishes."
        else:
            summary = database.prepared_summary(river, frequency)
            if not summary:
                message = "No prepared dataset yet. Select inputs and run preparation."
            elif not same_scope(context, river, frequency):
                message = "Loading saved prepared measurements for this river."
            elif not start or not end or start > end:
                message = "Choose a valid inclusive date range."
            else:
                measurements = summary["measurements"]
                left = [row["series_id"] for row in measurements
                        if row["kind"] == "weather" and row["station_id"] in (left or [])]
                right = [row["series_id"] for row in measurements
                         if row["kind"] == "water" and row["station_id"] in (right or [])]
                rows = database.prepared_chart_series(
                    sorted(set(left + right)), start, end, river, frequency)
                revision = f"{river}:{frequency}:{summary['run_id']}:{reset}"
                return prepared_chart(rows, left, right, start, end, revision,
                                      frequency=frequency, time_basis=summary["time_basis"])
        return prepared_chart([], [], [], start, end, revision, message, frequency=frequency)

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
        Input("model-frequency-toggle", "data-frequency"),
        Input("hourly-import-result", "data"),
        Input("hourly-weather-result", "data"),
        Input("hourly-selection-status", "children"),
        Input("hourly-weather-selection-status", "children"),
    )
    def refresh_inputs(_stations, river, _water, _weather, _tick, water, weather,
                        selected, previous_rows, context, frequency="daily",
                        _hourly_import=None, _hourly_weather=None, _hourly_water=None,
                        _hourly_weather_selection=None):
        same_river = same_scope(context, river, frequency)
        selection_changed = ctx.triggered_id == "preparation-measurements"
        filter_changed = ctx.triggered_id in (
            "preparation-water-categories", "preparation-weather-categories")
        if same_river and (manager.busy or selection_changed or filter_changed):
            rows = context.get("rows", [])
        else:
            rows = [] if manager.busy else table_rows(
                database.preparation_measurements(river, frequency), river, frequency)
        chosen = retained_selection(rows, previous_rows, selected, context, river,
                                    selection_changed, frequency)
        current_context = {"river": river, "frequency": frequency, "rows": rows, "selected_ids": chosen}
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
        State("preparation-selection-context", "data"),
        State("model-frequency-toggle", "data-frequency"),
        prevent_initial_call=True,
    )
    def start_preparation(clicks, river, rows, selected, context, frequency="daily"):
        if not clicks:
            return no_update, no_update
        try:
            ids = selected_inputs(context.get("rows", []) if context else [],
                                   context.get("selected_ids", []) if context else [],
                                   context, river, frequency)
            run_id = manager.start(ids, river, frequency=frequency)
            return {"river": river, "frequency": frequency, "run_id": run_id}, ""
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
        Input("model-frequency-toggle", "data-frequency"),
    )
    def render_run(selected, rows, context, river, _request, _tick, frequency="daily"):
        all_rows = context.get("rows", []) if context else []
        chosen = context.get("selected_ids", []) if context else []
        ids, preview = selection_preview(all_rows, chosen, context, river, frequency)
        snapshot = manager.snapshot(river, frequency)
        run = snapshot["run"]
        progress = sum(step["status"] == "completed" for step in run["steps"]) if run else 0
        status = ({"running": "Running…", "success": "Complete", "failed": "Failed — safe to retry"}
                  [run["status"]] if run else
                   "Another river or frequency is preparing…" if snapshot["busy"] else "Ready when you are")
        events = [html.Div([
            html.Time(event["time"]), html.Span(event["message"]),
        ], className=f"prep-event prep-event--{event['status']}")
            for event in run["events"]] if run else "No run started yet."
        return (
            snapshot["busy"] or not ids, preview, step_cards(run), progress, status,
            saved_view(saved_summary(river, snapshot, frequency)),
            events, not snapshot["busy"],
            ("" if rows else "No measurements match the selected categories." if all_rows else
              f"No {frequency} measurements yet. Check stations in Historical Measurements "
             "and download their data to see coverage."),
            "true" if snapshot["busy"] else "false",
        )

"""LamaH B target selection, trim review and observable snapshot publication."""

from datetime import datetime, timedelta

from dash import ALL, Input, Output, State, ctx, dash_table, dcc, html, no_update
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from flowmorrow.preparation import PreparationManager, STEPS
from flowmorrow.storage import preparation as storage
from flowmorrow.storage.chart_viewer import selected_gauges


TABLE_STYLE = {
    "style_table": {"overflowX": "auto"},
    "style_cell": {"textAlign": "left", "fontFamily": "inherit", "fontSize": 12,
                   "padding": "9px", "whiteSpace": "normal", "height": "auto"},
    "style_header": {"fontWeight": "600", "backgroundColor": "#edf3f6"},
}
SERIES_CHECKBOX = {"type": "preparation-series", "river": ALL, "target": ALL, "series": ALL}


def layout():
    return html.Div([
        html.Div([
            html.Div("MODEL / DATA PIPELINE", className="prep-eyebrow"),
            html.H2("Prepare LamaH B inputs"),
            html.P("Choose inputs → review trim and gaps → save an hourly dataset. "
                   "Training and Evaluation remain inactive.", className="muted"),
        ], className="prep-heading"),
        html.Section([
            html.H3("1 · Choose inputs"),
            html.Label("Target discharge gauge", htmlFor="preparation-target"),
            dcc.Dropdown(id="preparation-target", options=[], value=None, clearable=False,
                         placeholder="Choose a checked gauge with imported discharge"),
            html.P("Rows are incremental B basins, not full upstream catchments. "
                   "Keep gauges separate: upstream discharge is not summed. Immediate upstream "
                   "discharge starts included; upstream weather can be selected independently. "
                   "The target discharge is required. Unavailable series cannot be included.",
                   className="muted"),
            html.Div(id="preparation-input-notes", className="muted"),
            html.Div(id="preparation-basins", className="prep-input-matrix"),
            html.P("Weather is historical basin reanalysis, not a forecast. Source units are "
                   "retained: precipitation and SWE in mm; temperature in °C; discharge in m³/s.",
                   className="muted"),
        ], className="panel prep-inputs"),
        html.Section([
            html.H3("2 · Review trim and gaps"),
            html.Label("Optional trim · inclusive UTC dates"),
            dcc.DatePickerRange(id="preparation-trim", display_format="YYYY-MM-DD",
                                start_date=None, end_date=None, clearable=True),
            html.P("Leave dates blank to use the common valid range. Endpoint dates include all "
                   "shared hours of those days. No interpolation, donor filling or precipitation "
                   "zeros. Gaps remain missing; timestamps are never shifted.", className="muted"),
            html.Div(id="preparation-selection-summary", className="prep-selection-summary"),
            dash_table.DataTable(
                id="preparation-measurements", data=[],
                columns=[{"name": label, "id": key} for label, key in (
                    ("Series", "label"), ("Unit", "unit"), ("Source from (UTC)", "first_day"),
                    ("Source to (UTC)", "last_day"), ("Valid trim hours", "valid_count"),
                    ("Missing trim hours", "missing_count"), ("Longest gap (h)", "longest_gap"))],
                **TABLE_STYLE,
            ),
            html.Div([
                html.Button("Save preparation", id="preparation-start", disabled=True, n_clicks=0),
                html.Span(id="preparation-run-status", className="prep-run-status"),
            ], className="prep-run-actions"),
            html.Div(id="preparation-start-error", role="alert", className="prep-error"),
            html.Ol(id="preparation-steps", children=step_cards(), className="prep-steps",
                    **{"aria-live": "polite"}),
            html.Details([html.Summary("Run activity"), html.Div(id="preparation-events")],
                         className="prep-events"),
        ], className="panel prep-runner"),
        html.Section([
            html.H3("3 · Saved dataset"),
            html.Div(id="preparation-result", children=saved_view(None)),
            html.P("One snapshot per river. Only a successful save replaces it. Sources, "
                   "other rivers and existing snapshots remain unchanged on failure.",
                   className="muted"),
            html.Label("Chart date range · inclusive UTC dates"),
            dcc.DatePickerRange(id="preparation-chart-dates", display_format="YYYY-MM-DD"),
            html.Button("Reset filter", id="preparation-chart-reset-dates", n_clicks=0,
                        className="secondary"),
            dcc.Dropdown(id="preparation-chart-series", multi=True, options=[], value=[],
                         placeholder="Choose saved series"),
            dcc.Graph(id="preparation-chart", figure=snapshot_figure([], [])),
        ], className="panel prep-saved"),
        dcc.Store(id="preparation-input-context"),
        dcc.Store(id="preparation-preview"),
        dcc.Store(id="preparation-chart-context"),
    ], className="preparation-panel")


def input_table(rows, river, target, selected=None):
    """Native checkboxes in a semantic table; the target cannot be unchecked."""
    basins = {}
    for row in rows:
        basins.setdefault(row["station_id"], {})[row["parameter"]] = row
    body = []
    for basin in basins.values():
        gauge = next(iter(basin.values()))
        cells = []
        for variable in storage.VARIABLES:
            row = basin[variable]
            if not row["valid_count"]:
                cell = html.Span("—", title="No valid imported readings", className="muted",
                                 **{"aria-label": f"{series_label(row)} unavailable"})
            else:
                required = row["role"] == "target"
                checked = required or (row["default"] if selected is None else row["id"] in selected)
                cell = dcc.Checklist(
                    id=checkbox_id(row["id"], river, target),
                    options=[{
                        "label": html.Span(series_label(row), className="visually-hidden"),
                        "value": row["id"], "disabled": required,
                    }],
                    value=[row["id"]] if checked else [],
                    className="prep-series-checkbox",
                )
            cells.append(html.Td(cell, **{"data-variable": variable}))
        position = ("Target" if gauge["depth"] == 0 else
                    "Immediate upstream" if gauge["depth"] == 1 else f"Upstream · {gauge['depth']} links")
        body.append(html.Tr([
            html.Th(gauge["name"], scope="row"), html.Td(gauge["gauge_id"]), html.Td(position),
            *cells,
        ], className="prep-input-target" if gauge["depth"] == 0 else "",
            **{"data-station": gauge["station_id"]}))
    return html.Table([
        html.Thead(html.Tr([
            html.Th(label, scope="col") for label in (
                "Gauge / incremental basin", "LamaH ID", "Position", "Discharge",
                "Precipitation", "Temperature", "SWE")
        ])),
        html.Tbody(body),
    ])


def checkbox_id(series, river, target):
    return {"type": "preparation-series", "river": river, "target": target, "series": series}


def selected_inputs(values, controls, context, river, target):
    if not context or context.get("river") != river or context.get("target") != target:
        raise ValueError("Choose inputs for the current river and target.")
    if len(values or []) != len(controls or []):
        raise ValueError("Wait for the current input checkboxes to load.")
    available = {row["id"]: row for row in context["rows"]}
    selected = set()
    for value, control in zip(values or [], controls or []):
        if control.get("river") != river or control.get("target") != target:
            raise ValueError("Choose inputs for the current river and target.")
        if value:
            row = available.get(control["series"])
            if value != [control["series"]] or not row or not row["valid_count"]:
                raise ValueError("A selected series is unavailable. Refresh your inputs.")
            selected.add(row["id"])
    if not any(row["role"] == "target" and row["id"] in selected for row in context["rows"]):
        raise ValueError("Target discharge must remain selected.")
    return sorted(selected)


def series_label(row):
    return f"{row.get('name', row.get('station_name', ''))} · " + storage.VARIABLES.get(
        row["parameter"], (row["parameter"],))[0]


def snapshot_figure(rows, measurements, revision="", time_basis="UTC"):
    # Legacy snapshots can contain other parameters/units; never combine units.
    groups = list(dict.fromkeys((m["parameter"], m["unit"]) for m in measurements))
    if not groups:
        figure = go.Figure()
        figure.update_layout(template="plotly_white", title="No saved series selected")
        return figure
    figure = make_subplots(rows=len(groups), cols=1, shared_xaxes=True,
                           subplot_titles=[storage.VARIABLES.get(p, (p,))[0] for p, _ in groups])
    by_id = {}
    for row in rows:
        by_id.setdefault(row["series_id"], []).append(row)
    for m in measurements:
        data = by_id.get(m["series_id"], [])
        panel = groups.index((m["parameter"], m["unit"])) + 1
        figure.add_trace(go.Scatter(
            name=series_label(m), x=[r["day"] for r in data], y=[r["value"] for r in data],
            mode="lines", connectgaps=False,
            hovertemplate="%{x|%Y-%m-%d %H:%M} " + time_basis +
                          "<br>%{y}<extra>%{fullData.name}</extra>",
        ), row=panel, col=1)
        figure.update_yaxes(title_text=m["unit"], row=panel, col=1)
    figure.update_layout(template="plotly_white", height=max(320, 220 * len(groups)),
                          uirevision=revision, hovermode="x unified")
    figure.update_xaxes(title_text=time_basis, row=len(groups), col=1)
    return figure


def step_cards(run=None):
    steps = run["steps"] if run else [
        {"title": title, "status": "pending", "message": description}
        for _, title, description in STEPS]
    return [html.Li([
        html.Span("✓" if step["status"] == "completed" else
                  "!" if step["status"] == "failed" else f"{index:02}",
                  className="prep-step-icon", **{"aria-hidden": "true"}),
        html.Div([
            html.Div([html.Strong(step["title"]),
                      html.Span(step["status"], className="prep-step-status")],
                     className="prep-step-title"),
            html.P(step["message"], className="muted"),
        ], className="prep-step-body"),
    ], className=f"prep-step prep-step--{step['status']}")
        for index, step in enumerate(steps, 1)]


def saved_view(summary):
    if not summary:
        return html.P("No dataset yet. Choose inputs and save a preparation.", className="muted")
    return html.Div([
        html.Span("Legacy snapshot" if summary["source_type"] != "lamah_b" else
                  f"LamaH B · target station {summary['target_station_id']}",
                  className="prep-saved-badge"),
        html.Div(f"{summary['first_day']} → {summary['last_day']} · {summary['time_basis']}",
                 className="prep-date-range"),
        html.P(f"{summary['measurement_count']} series · {summary['step_count']:,} hours · "
               f"{summary['missing_count']:,} missing values · saved {summary['created_at'][:19]} UTC"),
        html.Ul([html.Li(f"{series_label(row)} ({row['unit']}) · "
                         f"{row['valid_count']:,} valid / {row['missing_count']:,} missing")
                 for row in summary["measurements"]]),
    ])


def chart_dates(summary, full=False):
    if not summary:
        return None, None
    first, last = summary["first_day"][:10], summary["last_day"][:10]
    if not full:
        first = max(first, (datetime.fromisoformat(last) - timedelta(days=30)).date().isoformat())
    return first, last


def register_callbacks(app, database):
    manager = PreparationManager(database)
    app.flowmorrow_preparation = manager

    @app.callback(
        Output("preparation-state", "data"),
        Output("preparation-poll", "disabled"), Output("global-activity", "data-preparing"),
        Input("preparation-request", "data"), Input("preparation-poll", "n_intervals"),
        Input("river-selector", "value"),
        State("preparation-state", "data"),
    )
    def poll_run(_request, _tick, river, previous):
        # This callback has no tab-local dependencies and never acquires the DB
        # lock. Completion cannot be held up by a preview or a chart refresh.
        state = {"river": river, **manager.snapshot(river)}
        return (state if state != previous else no_update,
                not state["busy"], str(state["busy"]).lower())

    @app.callback(
        Output("preparation-target", "options"), Output("preparation-target", "value"),
        Input("river-selector", "value"), Input("stations-data", "data"),
        Input("lamah-import-result", "data"),
        Input("catchment-area-water-selection-status", "children"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        State("preparation-target", "value"),
    )
    def targets(river, _stations, _import, _selection, _main_tab, _tab, previous):
        if manager.busy:
            return no_update, no_update
        gauges = [g for g in selected_gauges(database, river) if database.query(
            "SELECT 1 FROM lamah_discharge_hourly WHERE gauge_id=? AND isfinite(qobs) LIMIT 1",
            [g["gauge_id"]])]
        options = [{"label": f"{g['name']} · LamaH {g['gauge_id']}", "value": g["id"]} for g in gauges]
        value = previous if previous in {g["id"] for g in gauges} else None
        return options, value

    @app.callback(
        Output("preparation-basins", "children"), Output("preparation-input-context", "data"),
        Output("preparation-input-notes", "children"),
        Output("preparation-trim", "start_date"), Output("preparation-trim", "end_date"),
        Input("river-selector", "value"), Input("preparation-target", "value"),
        Input("stations-data", "data"), Input("lamah-import-result", "data"),
        Input("catchment-area-water-selection-status", "children"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        State("preparation-input-context", "data"),
        State(SERIES_CHECKBOX, "value"), State(SERIES_CHECKBOX, "id"),
    )
    def refresh_inputs(river, target, _stations, _import, _selection, _main_tab, _tab,
                       previous, values, controls):
        if manager.busy:
            return (no_update,) * 5
        same = bool(previous and previous["river"] == river and previous["target"] == target)
        try:
            rows, notes = database.preparation_measurements(river, target)
            selected = (selected_inputs(values, controls, previous, river, target)
                        if same and controls else None)
            current = input_table(rows, river, target, selected)
            return (current, {"river": river, "target": target, "rows": rows}, " ".join(notes),
                    no_update if same else None, no_update if same else None)
        except ValueError as exc:
            return [], None, str(exc), None, None

    @app.callback(
        Output("preparation-preview", "data"),
        Output("preparation-selection-summary", "children"),
        Output("preparation-measurements", "data"),
        Input(SERIES_CHECKBOX, "value"), Input("preparation-input-context", "data"),
        Input("preparation-trim", "start_date"), Input("preparation-trim", "end_date"),
        Input("river-selector", "value"), Input("preparation-target", "value"),
        State(SERIES_CHECKBOX, "id"),
    )
    def review(values, context, start, end, river, target, controls):
        if manager.busy:
            return None, "Preparation is running.", []
        try:
            ids = selected_inputs(values, controls, context, river, target)
            result = storage.preview(database, ids, river, target, start, end)
            summary = html.Div([
                html.Strong(f"{result['first_day']} → {result['last_day']} UTC"),
                html.P(f"{result['step_count']:,} hours · {result['complete_hours']:,} complete hours. "
                       "Usable training windows depend on future lookback and horizon settings."),
            ])
            request = {"river": river, "target": target, "ids": ids, "start": start, "end": end}
            return (request, summary,
                    [{**r, "label": series_label(r)} for r in result["measurements"]])
        except ValueError as exc:
            return None, str(exc), []

    @app.callback(
        Output("preparation-request", "data"), Output("preparation-start-error", "children"),
        Input("preparation-start", "n_clicks"),
        State("preparation-preview", "data"), State("river-selector", "value"),
        State("preparation-target", "value"), State(SERIES_CHECKBOX, "value"),
        State("preparation-input-context", "data"),
        State("preparation-trim", "start_date"), State("preparation-trim", "end_date"),
        State(SERIES_CHECKBOX, "id"),
        prevent_initial_call=True,
    )
    def start_preparation(clicks, preview, river, target, values, context, start, end, controls):
        if not clicks:
            return no_update, no_update
        try:
            ids = selected_inputs(values, controls, context, river, target)
            expected = {"river": river, "target": target, "ids": ids, "start": start, "end": end}
            if preview != expected:
                raise ValueError("Wait for the current input and trim preview before saving.")
            run = manager.start(ids, river, target=target, start=start, end=end)
            return {"river": river, "run_id": run}, ""
        except ValueError as exc:
            return no_update, str(exc)

    @app.callback(
        Output("preparation-start", "disabled"), Output("preparation-run-status", "children"),
        Output("preparation-steps", "children"),
        Output("preparation-result", "children"), Output("preparation-events", "children"),
        Input("preparation-preview", "data"), Input("river-selector", "value"),
        Input("preparation-state", "data"),
    )
    def render_run(preview, river, state):
        snapshot = (state if state and state.get("river") == river else manager.snapshot(river))
        run = snapshot["run"]
        return (
            snapshot["busy"] or not preview or preview.get("river") != river,
            run["message"] if run else "Another preparation is running." if snapshot["busy"] else "",
            step_cards(run),
            saved_view(snapshot["saved"]),
            [html.Div(f"{e['time']} · {e['message']}") for e in run["events"]] if run else [],
        )

    @app.callback(
        Output("preparation-chart-context", "data"),
        Output("preparation-chart-series", "options"), Output("preparation-chart-series", "value"),
        Output("preparation-chart-dates", "start_date"), Output("preparation-chart-dates", "end_date"),
        Input("river-selector", "value"), Input("preparation-state", "data"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        Input("preparation-chart-reset-dates", "n_clicks"),
        State("preparation-chart-context", "data"),
    )
    def chart_controls(river, state, _main_tab, _tab, _reset, previous):
        if manager.busy:
            return (no_update,) * 5
        summary = database.prepared_summary(river)
        context = {"river": river, "run_id": summary["run_id"] if summary else None}
        if context == previous:
            if ctx.triggered_id == "preparation-chart-reset-dates":
                return (no_update,) * 3 + chart_dates(summary, full=True)
            return (no_update,) * 5
        measurements = summary["measurements"] if summary else []
        options = [{"label": series_label(r), "value": r["series_id"]} for r in measurements]
        return context, options, [r["series_id"] for r in measurements], *chart_dates(summary)

    @app.callback(
        Output("preparation-chart", "figure"),
        Input("preparation-chart-context", "data"), Input("preparation-chart-series", "value"),
        Input("preparation-chart-dates", "start_date"), Input("preparation-chart-dates", "end_date"),
        Input("river-selector", "value"), Input("preparation-chart-reset-dates", "n_clicks"),
    )
    def chart(context, ids, start, end, river, reset):
        if manager.busy or not context or context.get("river") != river:
            return snapshot_figure([], [])
        summary = database.prepared_summary(river)
        if not summary or not start or not end or start > end:
            return snapshot_figure([], [])
        measurements = [r for r in summary["measurements"] if r["series_id"] in (ids or [])]
        rows = database.prepared_chart_series([r["series_id"] for r in measurements], start, end, river)
        return snapshot_figure(rows, measurements, f"{river}:{summary['run_id']}:{reset}",
                               summary["time_basis"])

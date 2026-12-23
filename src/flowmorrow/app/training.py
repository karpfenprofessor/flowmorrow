"""Single-target model training UI, styled like the Preparation workflow."""

from dash import Input, Output, State, dcc, html, no_update

from flowmorrow.app.preparation import step_cards
from flowmorrow.drainage import get_drainage
from flowmorrow.forecasting.training import (
    STEPS, TrainingManager, configuration_id, resolve_inputs, saved_model,
    selectable_measurements, target_options,
)


def section_heading(number, title, description):
    return html.Div([
        html.Span(str(number), className="prep-section-number"),
        html.Div([html.H3(title), html.P(description, className="muted")]),
    ], className="prep-section-heading")


def layout():
    return html.Div([
        html.Div([
            html.Div("MODEL / DATA PIPELINE", className="prep-eyebrow"),
            html.H2("Train your discharge model"),
            html.P("Choose a target gauge and the prepared measurements to include. "
                   "Each input selection has its own saved model.", className="muted"),
        ], className="prep-heading"),
        html.Section([
            section_heading(1, "Target station", "Select a prepared discharge gauge for this river."),
            html.Label("Water station", htmlFor="training-target"),
            dcc.Dropdown(id="training-target", options=[], value=None, clearable=False,
                          placeholder="Choose a prepared water station"),
            html.P("Target discharge is required. Choose additional prepared measurements:",
                   className="muted"),
            dcc.Checklist(id="training-measurements", options=[], value=[],
                          className="training-measurements"),
            dcc.Store(id="training-selection-scope"),
            html.Div(id="training-input-summary", className="prep-selection-summary"),
        ], className="panel prep-inputs"),
        html.Div([
            html.Section([
                section_heading(2, "Training", "72 hours of history · forecast leads 1–60 · LightGBM"),
                html.Div([
                    html.Button("Train model", id="training-start", disabled=True,
                                n_clicks=0, className="prep-start"),
                    html.Span(id="training-run-status", className="prep-run-status"),
                ], className="prep-run-actions"),
                html.Div(id="training-start-error", role="alert", className="prep-error"),
                html.Ol(id="training-steps", children=training_steps(), className="prep-steps",
                        **{"aria-live": "polite"}),
                html.Details([
                    html.Summary("Run activity"),
                    html.Div(id="training-events", children="No run started yet.",
                             className="log-output"),
                ], className="log-panel", open=False),
            ], className="panel prep-runner"),
            html.Section([
                section_heading(3, "Saved model", "Local model for this target and input selection."),
                html.Div(id="training-result", children=saved_view(None)),
                html.P("Failed training keeps the previous saved model. Predictions using live weather "
                       "forecasts are not part of this first version.", className="muted"),
            ], className="panel prep-saved"),
        ], className="prep-workspace"),
        dcc.Store(id="training-context"),
        dcc.Store(id="training-request"),
        dcc.Interval(id="training-poll", interval=1000, n_intervals=0, disabled=True),
    ], className="preparation-panel")


def training_steps(run=None):
    return step_cards(run or {"steps": [
        {"id": sid, "title": title, "message": description, "status": "pending"}
        for sid, title, description in STEPS]})


def input_preview(summary, river, target, frequency, selected_series=None):
    if frequency != "hourly":
        return False, "Hourly training only in this version. Switch to Hourly to train a model."
    if not get_drainage(river):
        return False, "No drainage mapping is configured for this river yet."
    if not summary:
        return False, "No saved hourly preparation. Prepare the target discharge and any optional inputs first."
    if not target:
        return False, ""
    try:
        inputs = resolve_inputs(summary, river, target, selected_series)
    except ValueError as exc:
        return False, str(exc)
    upstream = ", ".join(f"{row['station_name']} ({row['station_id']})"
                         for row in inputs["upstream"]) or "None selected"
    return True, html.Div([
        html.P([html.Strong("Upstream gauges: "), upstream]),
        html.P([html.Strong("Weather inputs: "),
                ", ".join(f"{row['station_name']} · {row['parameter']}" for row in inputs["weather"])
                or "None selected"]),
        html.P(f"Prepared history: {summary['first_day']} → {summary['last_day']} · UTC",
               className="muted"),
        html.P("Each historical cutoff uses only earlier discharge. Observed future weather stands "
               "in for forecast weather during training. Cutoffs are sampled every seven hours.",
               className="muted"),
    ])


def saved_view(manifest):
    if not manifest:
        return html.Div([
            html.Div("No model yet", className="prep-empty-title"),
            html.P("No model for this selection yet. Choose inputs and train a model.", className="muted"),
        ], className="prep-empty")
    metrics = manifest["metrics"]
    return [
        html.Span("Saved · Hourly · " + manifest["inputs"]["target"]["station_name"],
                  className="prep-saved-badge"),
        html.Div(f"{manifest['first_at']} → {manifest['last_at']}", className="prep-date-range"),
        html.P("Saved " + manifest["trained_at"][:19].replace("T", " ") + " UTC", className="muted"),
        html.Div([
            html.Div([html.Strong(value), html.Span(label)]) for value, label in [
                (f"{manifest['training_rows']:,}", "Training rows (final refit)"),
                (f"{metrics['mae']:.3f}", "Holdout MAE · m³/s"),
                (f"{metrics['persistence_mae']:.3f}", "Persistence MAE · m³/s"),
            ]
        ], className="prep-metrics"),
        html.P("Evaluation uses a chronological holdout with observed future weather, not a test of "
               "weather forecast accuracy. The saved model is then refitted on all usable rows.",
               className="muted"),
        html.P("This model did not beat persistence on the holdout." if
               metrics["mae"] >= metrics["persistence_mae"] else
               "This model beat persistence on the holdout.", className="muted"),
        html.P("Prepared snapshot: " + manifest["preparation_run_id"], className="muted"),
        html.Code(manifest["model_path"], className="training-model-path"),
        html.Details([
            html.Summary("Error by lead hour"),
            html.Div(html.Table([
                html.Thead(html.Tr([html.Th(label) for label in
                                    ("Lead hour", "Model MAE", "Persistence MAE")])),
                html.Tbody([html.Tr([html.Td(lead), html.Td(f"{row['mae']:.3f}"),
                                    html.Td(f"{row['persistence_mae']:.3f}")])
                            for lead, row in metrics["by_lead"].items()]),
            ]), className="log-output prep-result-table"),
        ], className="log-panel", open=False),
    ]


def register_callbacks(app, database):
    manager = TrainingManager(database)
    app.flowmorrow_training = manager

    @app.callback(
        Output("training-measurements", "options"), Output("training-measurements", "value"),
        Output("training-selection-scope", "data"),
        Input("training-context", "data"), Input("training-target", "value"),
        State("training-selection-scope", "data"), State("training-measurements", "value"),
    )
    def refresh_measurements(context, target, previous, selected):
        if not context or context["frequency"] != "hourly" or not target:
            return [], [], None
        summary = context.get("summary")
        scope = {"river": context["river"], "target": target,
                 "preparation": (summary or {}).get("run_id")}
        rows = selectable_measurements(summary, context["river"], target)
        options = [{"label": f"{row['parameter']} · {row['station_name']} · {row['station_id']}",
                    "value": row["series_id"]} for row in rows]
        available = {row["value"] for row in options}
        values = [value for value in (selected or []) if value in available] if scope == previous else [
            row["value"] for row in options]
        return options, values, scope

    @app.callback(
        Output("training-context", "data"),
        Output("training-target", "options"), Output("training-target", "value"),
        Output("training-target", "disabled"),
        Input("river-selector", "value"), Input("model-frequency-toggle", "data-frequency"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        Input("preparation-request", "data"), Input("preparation-poll", "n_intervals"),
        State("training-context", "data"), State("training-target", "value"),
    )
    def refresh_targets(river, frequency, _main, _model, _request, _tick, previous, target):
        same_scope = bool(previous and previous["river"] == river
                          and previous["frequency"] == frequency)
        if frequency != "hourly" or app.flowmorrow_preparation.busy:
            summary = previous.get("summary") if same_scope else None
        else:
            summary = database.prepared_summary(river, "hourly")
        context = {"river": river, "frequency": frequency, "summary": summary}
        options = target_options(summary, river) if frequency == "hourly" else []
        chosen = target if same_scope and target in {row["value"] for row in options} else None
        return (context if context != previous else no_update, options,
                chosen if chosen != target else no_update, not options or frequency != "hourly")

    @app.callback(
        Output("training-request", "data"), Output("training-start-error", "children"),
        Input("training-start", "n_clicks"),
        State("river-selector", "value"), State("model-frequency-toggle", "data-frequency"),
        State("training-target", "value"), State("training-context", "data"),
        State("training-measurements", "value"), State("training-selection-scope", "data"),
        prevent_initial_call=True,
    )
    def start_training(clicks, river, frequency, target, context, selected=None, scope=None):
        if not clicks:
            return no_update, no_update
        try:
            if not context or context["river"] != river or context["frequency"] != frequency:
                raise ValueError("The training scope changed. Select the target again.")
            if app.flowmorrow_preparation.busy:
                raise ValueError("Wait for preparation to finish before training.")
            if selected is not None and (not context.get("summary") or scope != {
                "river": river, "target": target, "preparation": context["summary"]["run_id"]
            }):
                raise ValueError("The measurement scope changed. Refresh the selection.")
            eligible, preview = input_preview(context["summary"], river, target, frequency, selected)
            if not eligible:
                raise ValueError(preview)
            kwargs = {"selected_series": selected} if selected is not None else {}
            run_id = manager.start(river, target, context["summary"]["run_id"], frequency, **kwargs)
            return {"river": river, "target": target, "run_id": run_id}, ""
        except ValueError as exc:
            return no_update, str(exc)

    @app.callback(
        Output("training-start", "disabled"), Output("training-input-summary", "children"),
        Output("training-steps", "children"),
        Output("training-run-status", "children"), Output("training-result", "children"),
        Output("training-events", "children"), Output("training-poll", "disabled"),
        Output("global-activity", "data-training"),
        Input("training-context", "data"), Input("training-target", "value"),
        Input("river-selector", "value"), Input("model-frequency-toggle", "data-frequency"),
        Input("training-request", "data"), Input("training-poll", "n_intervals"),
        Input("preparation-poll", "n_intervals"),
        Input("training-measurements", "value"),
    )
    def render_training(context, target, river, frequency, _request, _tick, _prep_tick, selected=None):
        summary = (context.get("summary") if context and context["river"] == river
                   and context["frequency"] == frequency else None)
        eligible, preview = input_preview(summary, river, target, frequency, selected)
        config_id = (configuration_id(resolve_inputs(summary, river, target, selected))
                     if eligible else None)
        snapshot = manager.snapshot(river, target if frequency == "hourly" else None)
        run = snapshot["run"]
        if run and selected is not None and run.get("selected_series") is not None and (
                set(run["selected_series"]) != set(selected)):
            run = None
        status = (run["message"] if run else "Another model is training…" if snapshot["busy"]
                  else "Ready when you are")
        preparing = app.flowmorrow_preparation.busy
        if preparing:
            preview = "Preparation is running. Wait for the saved dataset to refresh."
        events = [html.Div([
            html.Time(event["time"]), html.Span(event["message"]),
        ], className=f"prep-event prep-event--{event['status']}")
            for event in run["events"]] if run else "No run started yet."
        return (
            not eligible or snapshot["busy"] or preparing, preview, training_steps(run),
            status, saved_view(saved_model(database, river, target, config_id) if eligible else None),
            events, not snapshot["busy"], "true" if snapshot["busy"] else "false",
        )

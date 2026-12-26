"""Single-target model training UI, styled like the Preparation workflow."""

from dash import Input, Output, State, ctx, dcc, html, no_update

from flowmorrow.app.preparation import step_cards
from flowmorrow.drainage import get_drainage
from flowmorrow.forecasting.training import (
    STEPS, TrainingManager, configuration_id, resolve_inputs, saved_model,
    selectable_measurements, target_options, read_snapshot, build_rows, row_counts,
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
            html.P("Train a weather-driven model and a history-only comparison from your saved "
                   "LamaH B preparation. Each input selection has its own saved model pair.",
                   className="muted"),
        ], className="prep-heading"),
        html.Section([
            section_heading(1, "Saved preparation", "The target is fixed by Preparation. "
                            "Change it there, then save a new snapshot."),
            html.Label("Water station", htmlFor="training-target"),
            dcc.Dropdown(id="training-target", options=[], value=None, clearable=False,
                          placeholder="Save a LamaH B preparation first", disabled=True),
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
                    html.Button("Train models", id="training-start", disabled=True,
                                n_clicks=0, className="prep-start"),
                    html.Span(id="training-run-status", className="prep-run-status"),
                ], className="prep-run-actions"),
                html.Div(id="training-start-error", role="alert", className="prep-error"),
                html.Button("Check training rows", id="training-check", n_clicks=0),
                html.Div(id="training-row-counts", **{"aria-live": "polite"}),
                html.Ol(id="training-steps", children=training_steps(), className="prep-steps",
                        **{"aria-live": "polite"}),
                html.Details([
                    html.Summary("Run activity"),
                    html.Div(id="training-events", children="No run started yet.",
                             className="log-output"),
                ], className="log-panel", open=False),
            ], className="panel prep-runner"),
            html.Section([
                section_heading(3, "Saved models", "Weather-driven and history-only models for this selection."),
                html.Div(id="training-result", children=saved_view(None)),
                html.P("Failed training keeps the previous saved model. Predictions using live weather "
                       "forecasts are not part of this first version.", className="muted"),
            ], className="panel prep-saved"),
        ], className="prep-workspace"),
        dcc.Store(id="training-context"),
    ], className="preparation-panel")


def training_steps(run=None):
    return step_cards(run or {"steps": [
        {"id": sid, "title": title, "message": description, "status": "pending"}
        for sid, title, description in STEPS]})


def input_preview(summary, river, target, selected_series=None):
    if not summary:
        return False, "No saved hourly preparation. Open Model → Preparation and save a LamaH B snapshot first."
    if summary.get("source_type") != "lamah_b" and not get_drainage(river):
        return False, "Legacy snapshot. Save a new LamaH B preparation before training."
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
        html.P("Snapshot: " + summary["run_id"], className="muted"),
        html.P("Each historical cutoff uses only earlier discharge. Observed future weather stands "
               "in for forecast weather during training; future SWE is never used. "
               "LamaH cutoffs are at the end of the last observed hour. "
               "Cutoffs are sampled every seven hours.",
               className="muted"),
        html.P("Missing predictors stay missing; missing target/cutoff discharge is excluded. "
               "SWE describes past snow conditions and needs a timely source before live use. "
               "LamaH quality flags are retained as provenance, not used to filter values.",
               className="muted"),
    ])


def saved_view(manifest):
    if not manifest:
        return html.Div([
            html.Div("No model yet", className="prep-empty-title"),
            html.P("No model for this selection yet. Choose inputs and train a model.", className="muted"),
        ], className="prep-empty")
    metrics = manifest["metrics"]
    history = metrics.get("history_only")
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
            ] + ([(f"{history['mae']:.3f}", "History-only MAE · m³/s")] if history else [])
        ], className="prep-metrics"),
        html.P("Holdout with historical weather in place of forecasts. This is not a test of "
               "weather forecast accuracy. The saved model is then refitted on all usable rows.",
               className="muted"),
        html.P("This model did not beat persistence on the holdout." if
               metrics["mae"] >= metrics["persistence_mae"] else
               "This model beat persistence on the holdout.", className="muted"),
        html.P("Prepared snapshot: " + manifest["preparation_run_id"], className="muted"),
        html.P(f"{metrics['train_rows']:,} training rows · {metrics['test_rows']:,} holdout rows · "
               f"split {metrics['split_at']} UTC", className="muted"),
        html.Code(manifest["model_path"], className="training-model-path"),
        html.Details([
            html.Summary("Error by lead hour"),
            html.Div(html.Table([
                html.Thead(html.Tr([html.Th(label) for label in
                                    ("Lead hour", "Weather-driven MAE", "History-only MAE", "Persistence MAE")])),
                html.Tbody([html.Tr([html.Td(lead), html.Td(f"{row['mae']:.3f}"),
                                    html.Td(f"{history['by_lead'][lead]['mae']:.3f}" if history else "—"),
                                    html.Td(f"{row['persistence_mae']:.3f}")])
                            for lead, row in metrics["by_lead"].items()]),
            ]), className="log-output prep-result-table"),
        ], className="log-panel", open=False),
    ]


def register_callbacks(app, database):
    manager = TrainingManager(database)
    app.flowmorrow_training = manager

    @app.callback(
        Output("training-poll", "disabled"), Output("global-activity", "data-training"),
        Output("training-state", "data"),
        Input("training-request", "data"), Input("training-poll", "n_intervals"),
    )
    def poll_training(_request, _tick):
        busy = manager.busy
        return not busy, "true" if busy else "false", {"busy": busy, "tick": _tick,
                                                      "request": _request}

    @app.callback(
        Output("training-row-counts", "children"),
        Input("training-check", "n_clicks"), Input("training-context", "data"),
        Input("training-measurements", "value"),
        prevent_initial_call=True,
    )
    def check_rows(clicks, context, selected):
        if ctx.triggered_id != "training-check" or not clicks:
            return ""
        try:
            if manager.busy or app.flowmorrow_preparation.busy:
                raise ValueError("Wait for the current model/preparation job to finish.")
            if not context or not context.get("summary"):
                raise ValueError("Save a preparation first.")
            summary = context["summary"]
            summary, inputs, observations = read_snapshot(
                database, context["river"], summary["target_station_id"], summary["run_id"],
                selected_series=selected)
            counts = row_counts(build_rows(observations, inputs), summary)
            return (f"{counts['train_rows']:,} training rows · {counts['test_rows']:,} holdout rows · "
                    f"{counts['train_cutoffs']:,} training cutoffs · {counts['test_cutoffs']:,} holdout cutoffs. "
                    f"{'Ready to train.' if counts['sufficient'] else 'Not enough usable history.'}")
        except ValueError as exc:
            return str(exc)

    @app.callback(
        Output("training-measurements", "options"), Output("training-measurements", "value"),
        Output("training-selection-scope", "data"),
        Input("training-context", "data"), Input("training-target", "value"),
        State("training-selection-scope", "data"), State("training-measurements", "value"),
    )
    def refresh_measurements(context, target, previous, selected):
        if not context or not target:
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
        Input("river-selector", "value"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        Input("preparation-request", "data"), Input("preparation-poll", "n_intervals"),
        State("training-context", "data"), State("training-target", "value"),
    )
    def refresh_targets(river, _main, _model, _request, _tick, previous, target):
        same_scope = bool(previous and previous["river"] == river)
        if app.flowmorrow_preparation.busy:
            summary = previous.get("summary") if same_scope else None
        else:
            summary = database.prepared_summary(river)
        context = {"river": river, "summary": summary}
        options = target_options(summary, river)
        chosen = target if same_scope and target in {row["value"] for row in options} else None
        if summary and summary.get("source_type") == "lamah_b" and options:
            chosen = summary["target_station_id"]
        return (context if context != previous else no_update, options,
                chosen if chosen != target else no_update,
                not options or bool(summary and summary.get("source_type") == "lamah_b"))

    @app.callback(
        Output("training-request", "data"), Output("training-start-error", "children"),
        Input("training-start", "n_clicks"),
        State("river-selector", "value"),
        State("training-target", "value"), State("training-context", "data"),
        State("training-measurements", "value"), State("training-selection-scope", "data"),
        prevent_initial_call=True,
    )
    def start_training(clicks, river, target, context, selected=None, scope=None):
        if not clicks:
            return no_update, no_update
        try:
            if not context or context["river"] != river:
                raise ValueError("The training scope changed. Select the target again.")
            if app.flowmorrow_preparation.busy:
                raise ValueError("Wait for preparation to finish before training.")
            if selected is not None and (not context.get("summary") or scope != {
                "river": river, "target": target, "preparation": context["summary"]["run_id"]
            }):
                raise ValueError("The measurement scope changed. Refresh the selection.")
            eligible, preview = input_preview(context["summary"], river, target, selected)
            if not eligible:
                raise ValueError(preview)
            kwargs = {"selected_series": selected} if selected is not None else {}
            run_id = manager.start(river, target, context["summary"]["run_id"], **kwargs)
            return {"river": river, "target": target, "run_id": run_id}, ""
        except ValueError as exc:
            return no_update, str(exc)

    @app.callback(
        Output("training-start", "disabled"), Output("training-input-summary", "children"),
        Output("training-steps", "children"),
        Output("training-run-status", "children"), Output("training-result", "children"),
        Output("training-events", "children"),
        Input("training-context", "data"), Input("training-target", "value"),
        Input("river-selector", "value"),
        Input("training-request", "data"), Input("training-poll", "n_intervals"),
        Input("preparation-poll", "n_intervals"),
        Input("training-measurements", "value"),
        Input("training-state", "data"),
    )
    def render_training(context, target, river, _request, _tick, _prep_tick, selected=None, _state=None):
        summary = context.get("summary") if context and context["river"] == river else None
        eligible, preview = input_preview(summary, river, target, selected)
        config_id = (configuration_id(resolve_inputs(summary, river, target, selected))
                     if eligible else None)
        snapshot = manager.snapshot(river, target)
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
        manifest = saved_model(database, river, target, config_id) if eligible else None
        result = saved_view(manifest)
        if manifest and manifest["preparation_run_id"] != summary["run_id"]:
            result = [html.P("These models belong to an older preparation. Retrain before replay "
                             "or prediction.", role="alert"), html.Div(result)]
        return (
            not eligible or snapshot["busy"] or preparing, preview, training_steps(run),
            status, result, events,
        )

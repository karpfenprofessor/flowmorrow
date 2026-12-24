"""Interactive saved-model replay and independent, pre-refit holdout metrics."""

from datetime import timedelta
from hashlib import sha256

from dash import Input, Output, State, ctx, dcc, html, no_update
from lightgbm.basic import LightGBMError
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from flowmorrow.forecasting.evaluation import (
    chart_window, date_window, model_options, replay, timestamp,
)
from flowmorrow.forecasting.training import configuration_label, saved_model, saved_models


def empty_chart(message):
    figure = go.Figure()
    figure.add_annotation(text=message, x=0.5, y=0.5, xref="paper", yref="paper",
                          showarrow=False)
    figure.update_layout(template="plotly_white", height=350)
    return figure


def trace_uid(series_id):
    # Plotly uses the uid as a CSS class selector when cleaning up a graph.
    return f"series-{sha256(series_id.encode('utf-8')).hexdigest()[:16]}"


def layout():
    return html.Div([
        html.Div([
            html.Div("MODEL / EVALUATION", className="prep-eyebrow"),
            html.H2("Evaluate your discharge model"),
            html.P("Replay a historical hour, then compare the original held-out errors "
                   "with persistence.", className="muted"),
        ], className="prep-heading"),
        html.Section([
            html.Div([
                html.Div([
                    html.Label("Water station", htmlFor="evaluation-target"),
                    dcc.Dropdown(id="evaluation-target", options=[], value=None,
                                 clearable=False, placeholder="Choose a station with a saved model"),
                ]),
                html.Div([
                    html.Label("Model", htmlFor="evaluation-model"),
                    dcc.Dropdown(id="evaluation-model", options=[], value=None,
                                 clearable=False, placeholder="Choose a saved input configuration"),
                ]),
                html.Div([
                    html.Label("Date range (UTC, inclusive)"),
                    html.Div([
                        html.Button("←", id="evaluation-previous", n_clicks=0, disabled=True,
                                    title="Previous 10-day window",
                                    **{"aria-label": "Previous 10-day window"}),
                        dcc.DatePickerRange(id="evaluation-dates", display_format="YYYY-MM-DD"),
                        html.Button("→", id="evaluation-next", n_clicks=0, disabled=True,
                                    title="Next 10-day window",
                                    **{"aria-label": "Next 10-day window"}),
                    ], className="evaluation-date-navigation"),
                ]),
            ], className="chart-controls"),
            html.P(id="evaluation-model-status", role="status", className="muted"),
            html.P("Click an hourly discharge point to predict the next 1–60 hours. "
                   "Target and upstream gauges are shown initially. Downstream reference gauges "
                   "and temperatures are hidden; toggle them in the legend. "
                   "Temperature is on the right axis; precipitation bars are below.",
                   className="muted"),
            html.P("Replay using observed future weather. The saved model was refitted on all "
                   "usable rows: this replay is exploratory, not an independent accuracy test. "
                   "Weather traces show prepared inputs, including fills; model features exclude "
                   "interpolated past temperature and count fallback rainfall zeros separately.",
                   className="muted"),
            html.Div(id="evaluation-replay-status", role="status", **{"aria-live": "polite"}),
            dcc.Loading(dcc.Graph(id="evaluation-chart",
                                 figure=empty_chart("Choose a saved hourly model."))),
        ], className="panel"),
        html.Section([
            html.H3("Held-out error by lead hour"),
            html.P("Recorded during training, before the final refit, using the newest 20% "
                   "of the prepared period. Observed future weather was used here too; "
                   "this does not measure weather forecast accuracy or flood reliability.",
                   className="muted"),
            html.Div(id="evaluation-metrics", className="prep-metrics"),
            dcc.Graph(id="evaluation-lead-chart",
                      figure=empty_chart("No saved evaluation selected.")),
        ], className="panel"),
        dcc.Store(id="evaluation-context"),
    ], className="preparation-panel")


def replay_chart(inputs, observations, start, end, scope, prediction=None):
    figure = make_subplots(rows=2, cols=1, shared_xaxes=True,
                           row_heights=[0.74, 0.26], vertical_spacing=0.07,
                           specs=[[{"secondary_y": True}], [{}]])
    grid = pd.date_range(start, end, freq="h")
    series = [inputs["target"], *inputs["upstream"], *inputs["weather"],
              *inputs.get("downstream", [])]
    for row in series:
        values = observations[observations.series_id == row["series_id"]]
        values = values.set_index("observed_at").reindex(grid)
        name = f"{row['station_name']} · {row['parameter'].replace('_', ' ')}"
        downstream = row in inputs.get("downstream", [])
        if downstream:
            name += " · downstream reference (not a model input)"
        common = dict(x=grid, y=values.value.tolist(), name=name, uid=trace_uid(row["series_id"]))
        if row["parameter"] == "precipitation":
            figure.add_trace(go.Bar(**common, opacity=0.65,
                                   customdata=values.fill_method.fillna("observed").tolist(),
                                   hovertemplate="%{x}<br>%{y} mm<br>%{customdata}<extra>%{fullData.name}</extra>"),
                             row=2, col=1)
        else:
            discharge = row["parameter"] == "discharge"
            figure.add_trace(go.Scatter(
                **common, mode="lines+markers" if discharge else "lines",
                marker={"size": 4}, connectgaps=False,
                visible="legendonly" if downstream or not discharge else True,
                customdata=[["discharge" if discharge else "temperature"]] * len(grid),
                line={"width": 2 if row == inputs["target"] else 1},
            ), row=1, col=1, secondary_y=not discharge)
    if prediction:
        times = [prediction["cutoff"], *prediction["times"]]
        figure.add_trace(go.Scatter(
            x=times, y=[prediction["discharge_now"], *prediction["predicted"]],
            name="Predicted discharge · refitted model", mode="lines+markers",
            line={"color": "#df7429", "width": 3},
        ), row=1, col=1, secondary_y=False)
        figure.add_trace(go.Scatter(
            x=times, y=[prediction["discharge_now"]] * len(times),
            name="Persistence baseline", mode="lines",
            line={"color": "#777", "dash": "dash"},
        ), row=1, col=1, secondary_y=False)
        figure.add_vrect(
            x0=prediction["cutoff"] - timedelta(hours=71), x1=prediction["cutoff"],
            fillcolor="#5489a4", opacity=0.08, line_width=0)
        # A plain shape avoids Plotly's timestamp arithmetic in annotated vlines.
        figure.add_shape(type="line", x0=prediction["cutoff"], x1=prediction["cutoff"],
                         y0=0, y1=1, xref="x", yref="paper",
                         line={"color": "#df7429", "dash": "dot"})
    figure.update_yaxes(title_text="Discharge (m³/s)", row=1, col=1, secondary_y=False)
    figure.update_yaxes(title_text="Temperature (°C)", row=1, col=1, secondary_y=True)
    figure.update_yaxes(title_text="Precipitation (mm)", row=2, col=1, rangemode="tozero")
    # Keep the requested period; history shading must not expand the chart.
    # Explicit ranges on both matched axes also let uirevision retain user zoom.
    figure.update_xaxes(range=[start, end], autorange=False)
    figure.update_xaxes(title_text="Time (UTC)", row=2, col=1)
    figure.update_layout(template="plotly_white", height=720, hovermode="x unified",
                         barmode="group", clickmode="event", uirevision=scope,
                         legend={"orientation": "h", "y": -0.15},
                         margin={"l": 65, "r": 65, "t": 25, "b": 120})
    return figure


def lead_chart(manifest):
    metrics = manifest["metrics"]
    leads = sorted(metrics["by_lead"], key=int)
    figure = go.Figure()
    for key, name in (("mae", "Model"), ("persistence_mae", "Persistence")):
        figure.add_trace(go.Scatter(
            x=[int(lead) for lead in leads],
            y=[metrics["by_lead"][lead][key] for lead in leads],
            name=name, mode="lines+markers"))
    figure.update_layout(template="plotly_white", height=350,
                         xaxis_title="Lead hour", yaxis_title="Holdout MAE (m³/s)",
                         hovermode="x unified")
    cards = [html.Div([html.Strong(value), html.Span(label)]) for value, label in [
        (f"{metrics['mae']:.3f}", "Model MAE · m³/s"),
        (f"{metrics['persistence_mae']:.3f}", "Persistence MAE · m³/s"),
        (f"{metrics['test_rows']:,}", "Held-out rows"),
    ]]
    return figure, cards


def register_callbacks(app, database):
    @app.callback(
        Output("evaluation-target", "options"), Output("evaluation-target", "value"),
        Output("evaluation-target", "disabled"),
        Output("evaluation-context", "data"),
        Output("evaluation-dates", "start_date"), Output("evaluation-dates", "end_date"),
        Output("evaluation-model-status", "children"),
        Output("evaluation-model", "options"), Output("evaluation-model", "value"),
        Output("evaluation-model", "disabled"),
        Input("river-selector", "value"), Input("model-frequency-toggle", "data-frequency"),
        Input("main-tabs", "value"), Input("model-tabs", "value"),
        Input("evaluation-target", "value"), Input("training-poll", "n_intervals"),
        Input("preparation-poll", "n_intervals"),
        Input("evaluation-previous", "n_clicks"), Input("evaluation-next", "n_clicks"),
        Input("evaluation-dates", "start_date"), Input("evaluation-dates", "end_date"),
        State("evaluation-context", "data"),
        Input("evaluation-model", "value"),
    )
    def refresh(river, frequency, main_tab, model_tab, target, _tick, _prep_tick,
                _previous_clicks, _next_clicks, start_date, end_date, previous, model_id=None):
        if frequency != "hourly":
            return [], None, True, None, None, None, "Switch to Hourly to evaluate a model.", [], None, True
        if main_tab != "model" or model_tab != "evaluation":
            return (no_update,) * 10
        try:
            options = model_options(database, river)
            same_river = previous and previous["river"] == river
            chosen = target if same_river and target in {o["value"] for o in options} else (
                options[0]["value"] if options else None)
            models = saved_models(database, river, chosen)
            same_station = same_river and previous["target"] == chosen
            manifest = next((row for row in models if same_station
                             and row["configuration_id"] == model_id), models[0] if models else None)
            if not manifest:
                return (options, None, True, None, None, None,
                        "Train an hourly model for this river first.", [], None, True)
            model_options_list = [{
                "label": configuration_label(row) + " · " + row["trained_at"][:19],
                "value": row["configuration_id"],
            } for row in models]
            context = {"river": river, "target": chosen, "model_file": manifest["model_file"],
                       "configuration_id": manifest["configuration_id"],
                       "preparation_run_id": manifest["preparation_run_id"]}
            summary = database.prepared_summary(river, "hourly")
            context["current_preparation_run_id"] = summary["run_id"] if summary else None
            unchanged = context == previous
            direction = {"evaluation-previous": "previous", "evaluation-next": "next"}.get(ctx.triggered_id)
            start, end = date_window(manifest, start_date if same_river else None,
                                     end_date if same_river else None, direction)
            # Do not rewrite custom dates on ordinary date edits (including
            # temporarily incomplete ranges). Only station/model changes or arrows
            # choose a new window.
            update_dates = not unchanged or direction is not None
            return (options, chosen if chosen != target else no_update, False,
                    no_update if unchanged else context,
                    start if update_dates and start != start_date else no_update,
                    end if update_dates and end != end_date else no_update,
                    f"Saved {manifest['trained_at'][:19]} · UTC · "
                    f"Prepared snapshot {manifest['preparation_run_id']}",
                    model_options_list, manifest["configuration_id"], False)
        except (ValueError, OSError, KeyError) as exc:
            return [], None, True, None, None, None, str(exc), [], None, True

    @app.callback(
        Output("evaluation-previous", "disabled"), Output("evaluation-next", "disabled"),
        Input("evaluation-context", "data"), Input("evaluation-dates", "start_date"),
        Input("evaluation-dates", "end_date"),
    )
    def navigation(context, start, end):
        if not context or not start or not end:
            return True, True
        manifest = saved_model(database, context["river"], context["target"],
                               context.get("configuration_id"))
        if not manifest or timestamp(end) < timestamp(start):
            return True, True
        return (timestamp(start).date() <= timestamp(manifest["first_at"]).date(),
                timestamp(end).date() >= timestamp(manifest["last_at"]).date())

    @app.callback(
        Output("evaluation-chart", "figure"), Output("evaluation-replay-status", "children"),
        Output("evaluation-lead-chart", "figure"), Output("evaluation-metrics", "children"),
        Input("evaluation-context", "data"), Input("evaluation-dates", "start_date"),
        Input("evaluation-dates", "end_date"), Input("evaluation-chart", "clickData"),
        Input("river-selector", "value"), Input("model-frequency-toggle", "data-frequency"),
        Input("evaluation-target", "value"),
        State("evaluation-chart", "relayoutData"),
        Input("evaluation-model", "value"),
    )
    def render(context, start, end, click, river, frequency, target, relayout=None, model_id=None):
        if (not context or context["river"] != river or frequency != "hourly"
                or context["target"] != target
                or model_id is not None and context.get("configuration_id") != model_id):
            return empty_chart("Choose a saved hourly model."), "", empty_chart("No evaluation selected."), []
        if ctx.triggered_id == "evaluation-chart":
            # Unified hover can put temperature before discharge in clickData.
            point = next((point for point in (click or {}).get("points", [])
                          if point.get("customdata") == ["discharge"]), None)
            if point is None:
                return (no_update,) * 4
        else:
            point = None
        manifest = saved_model(database, river, context["target"], context.get("configuration_id"))
        metrics_figure, cards = lead_chart(manifest) if manifest else (
            empty_chart("No saved evaluation selected."), [])
        if not start or not end:
            return empty_chart("Choose a date range."), "", metrics_figure, cards
        try:
            manifest, inputs, observations, first, last = chart_window(
                database, river, context["target"], context["model_file"], start, end)
            prediction = None
            status = "Click a discharge point to replay a forecast."
            if point:
                try:
                    cutoff = timestamp(point["x"])
                    if not first <= cutoff <= last:
                        raise ValueError("Choose a discharge point in the displayed date range.")
                    prediction = replay(database, river, context["target"],
                                        context["model_file"], cutoff)
                    status = (f"Replay from {cutoff.isoformat(' ')} UTC · "
                              f"{len(prediction['predicted'])} hourly discharge predictions · "
                              "observed future weather · not an independent test.")
                    if prediction["times"][-1] > pd.Timestamp(last).to_datetime64():
                        status += " Pan right or expand the date range to see the full horizon."
                except (ValueError, OSError, LightGBMError) as exc:
                    status = str(exc)
            scope = f"{river}:{context['target']}:{context['model_file']}:{start}:{end}"
            figure = replay_chart(inputs, observations, first, last, scope, prediction)
            if point and relayout:
                # Matched subplot axes can autorange when a new shape is added,
                # even with uirevision. Carry the browser's actual zoom explicitly.
                for axis in ("xaxis", "xaxis2"):
                    bounds = relayout.get(f"{axis}.range")
                    if bounds is None and f"{axis}.range[0]" in relayout:
                        bounds = [relayout[f"{axis}.range[0]"], relayout[f"{axis}.range[1]"]]
                    if bounds and not relayout.get(f"{axis}.autorange"):
                        figure.update_xaxes(range=bounds, autorange=False)
                        break
            return figure, status, metrics_figure, cards
        except (ValueError, OSError) as exc:
            return empty_chart("Replay unavailable."), str(exc), metrics_figure, cards

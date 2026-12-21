"""Manual weather forecast sync and saved station charts."""

from collections import defaultdict
from threading import Lock
from zoneinfo import ZoneInfo

from dash import Input, Output, State, dcc, html, no_update, set_props
import duckdb
import httpx
import plotly.graph_objects as go

from flowmorrow.providers.weather_forecast import sync_forecast
from flowmorrow.rivers import RIVERS


VIENNA = ZoneInfo("Europe/Vienna")


def layout():
    return html.Main([
        html.Header([
            html.Div([
                html.Div("FORECAST / WEATHER", className="prep-eyebrow"),
                html.H2("Station weather forecasts"),
                html.P("Hourly precipitation and air temperature from GeoSphere Austria’s "
                       "1 km forecast grid, at your selected weather stations. Times are local to Austria.",
                       className="muted"),
            ]),
            html.Div([
                html.Fieldset(html.Button("Load Weather Forecast", id="forecast-sync",
                                          n_clicks=0, disabled=True),
                              id="forecast-action", className="forecast-action"),
                html.P(id="forecast-freshness", className="muted"),
                html.Div(id="forecast-error", role="alert", className="prep-error"),
            ], className="forecast-controls"),
        ], className="prep-heading forecast-heading"),
        html.Div(id="forecast-cards", className="forecast-grid"),
    ], className="preparation-panel")


def station_card(station, hours):
    content = html.P("No saved forecast — click Load Weather Forecast.", className="muted")
    if hours:
        # Categorical local labels keep the repeated autumn hour distinct.
        labels = [r["valid_at"].astimezone(VIENNA).strftime("%d %b %H:%M %Z") for r in hours]
        fig = go.Figure()
        fig.add_bar(name="Precipitation", x=labels, y=[r["precipitation"] for r in hours],
                    marker_color="#489bb7", hovertemplate="%{y:.2f} mm<extra>Precipitation</extra>")
        fig.add_scatter(name="Temperature", x=labels, y=[r["temperature"] for r in hours],
                        mode="lines", yaxis="y2", line=dict(color="#bb633a", width=2),
                        hovertemplate="%{y:.1f} °C<extra>Temperature</extra>")
        fig.update_layout(
            template="plotly_white", hovermode="x unified",
            margin=dict(l=42, r=42, t=4, b=55), font=dict(family="inherit", size=11),
            legend=dict(orientation="h", y=-0.26),
            xaxis=dict(type="category", tickmode="array", tickvals=labels[::12],
                       ticktext=[t[:12] for t in labels[::12]]),
            yaxis=dict(title="mm", rangemode="tozero"),
            yaxis2=dict(title="°C", overlaying="y", side="right", showgrid=False),
        )
        content = dcc.Graph(figure=fig, responsive=True, style={"height": "245px"},
                            config={"displayModeBar": False})
    return html.Article([html.H3(station["name"]), content], className="panel forecast-card")


def register_callbacks(app, database):
    locks = {river: Lock() for river in RIVERS}

    @app.callback(Input("forecast-sync", "n_clicks"),
                  State("river-selector", "value"), prevent_initial_call=True,
                  running=[(Output("forecast-action", "disabled"), True, False),
                           (Output("forecast-sync", "children"), "Loading…", "Load Weather Forecast")])
    def sync(clicks, river):
        if not clicks or not locks[river].acquire(blocking=False):
            return
        try:
            sync_forecast(database, river)
            error = ""
        except (httpx.HTTPError, RuntimeError, ValueError, duckdb.Error) as exc:
            error = f"Forecast load failed. Previous forecast retained. {exc}"
        finally:
            locks[river].release()
        # Notify the view after completion without blocking river-change
        # callbacks behind an in-flight download in Dash's dependency graph.
        set_props("forecast-result", {"data": {"river": river, "error": error}})

    @app.callback(Output("forecast-cards", "children"), Output("forecast-freshness", "children"),
                  Output("forecast-sync", "disabled"), Output("forecast-error", "children"),
                  Input("river-selector", "value"), Input("main-tabs", "value"),
                  Input("forecast-tabs", "value"), Input("forecast-result", "data"))
    def display(river, tab, subtab, result):
        if tab != "forecast" or subtab != "weather":
            return (no_update,) * 4
        stations = [s for s in database.selected_stations(river) if s["kind"] == "weather"]
        run, hours = database.weather_forecast(river)
        by_station = defaultdict(list)
        for row in hours:
            by_station[row["station_id"]].append(row)
        cards = [station_card(s, by_station[s["id"]]) for s in stations]
        freshness = "No saved forecast for this river."
        if run:
            model, synced = [run[k].astimezone(VIENNA).strftime("%d %b %Y %H:%M %Z")
                             for k in ("model_run", "synced_at")]
            freshness = f"Model run: {model} · Last successful sync: {synced}"
        error = result["error"] if result and result["river"] == river else ""
        return (cards or html.P("Select weather stations in Historical Measurements.",
                                className="muted"), freshness, not stations, error)

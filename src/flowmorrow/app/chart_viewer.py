"""Linked discharge and incremental B basin precipitation charts."""

from collections import defaultdict
from datetime import date, timedelta

from dash import Input, Output, State, dcc, html, no_update
import plotly.graph_objects as go
from plotly.colors import qualitative
from plotly.subplots import make_subplots

from flowmorrow.storage.chart_viewer import coverage, measurements, selected_gauges


def layout():
    return html.Main([
        html.Section([
            html.H2("Chart Viewer"),
            html.P("Hourly discharge and LamaH B basin precipitation for water stations "
                   "checked in Catchment Area. Dates and times are UTC. Missing readings "
                   "remain gaps. Click a station in the legend to toggle both series.",
                   className="muted"),
            html.Label("Date range (inclusive, UTC)", htmlFor="chart-viewer-dates"),
            html.Div(dcc.DatePickerRange(
                id="chart-viewer-dates", display_format="YYYY-MM-DD",
                minimum_nights=0, clearable=True,
            )),
            dcc.Store(id="chart-viewer-context"),
            html.P(id="chart-viewer-status", role="status"),
            dcc.Loading(dcc.Graph(id="chart-viewer-chart", responsive=True,
                                  style={"height": "720px"},
                                  config={"displaylogo": False, "scrollZoom": True})),
        ], className="panel"),
    ], className="chart-viewer")


def figure(gauges=(), discharge=(), precipitation=(), revision=None):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.1,
                        subplot_titles=("Gauge discharge", "Incremental B basin precipitation"))
    for row_number, rows, unit in ((1, discharge, "m³/s"), (2, precipitation, "mm")):
        grouped = defaultdict(list)
        for item in rows:
            grouped[item["gauge_id"]].append(item)
        for index, gauge in enumerate(gauges):
            x, y = [], []
            previous = None
            for item in grouped[gauge["gauge_id"]]:
                stamp = item["observed_at"]
                # Insert one explicit break without expanding years of missing hours.
                if previous is not None and stamp - previous > timedelta(hours=1):
                    x.append(previous + timedelta(hours=1))
                    y.append(None)
                x.append(stamp)
                y.append(item["value"])
                previous = stamp
            fig.add_trace(go.Scattergl(
                x=x, y=y, mode="lines", connectgaps=False,
                name=f"{gauge['name']} · LamaH {gauge['gauge_id']}",
                legendgroup=str(gauge["gauge_id"]), showlegend=row_number == 1,
                line=dict(color=qualitative.Dark24[index % len(qualitative.Dark24)], width=1.5),
                hovertemplate=f"%{{x|%Y-%m-%d %H:%M}} UTC<br>%{{y:.3f}} {unit}<extra>%{{fullData.name}}</extra>",
            ), row=row_number, col=1)
    fig.update_layout(
        template="plotly_white", height=720, hovermode="x unified",
        margin=dict(l=70, r=25, t=55, b=70),
        legend=dict(orientation="h", y=-0.12, groupclick="togglegroup"),
        uirevision=revision,
    )
    fig.update_yaxes(title_text="Discharge (m³/s)", rangemode="tozero", row=1, col=1)
    fig.update_yaxes(title_text="Precipitation (mm / hour)", rangemode="tozero", row=2, col=1)
    fig.update_xaxes(type="date")
    fig.update_xaxes(title_text="Time (UTC)", row=2, col=1)
    return fig


def register_callbacks(app, database):
    @app.callback(
        Output("chart-viewer-dates", "min_date_allowed"),
        Output("chart-viewer-dates", "max_date_allowed"),
        Output("chart-viewer-dates", "start_date"),
        Output("chart-viewer-dates", "end_date"),
        Output("chart-viewer-context", "data"),
        Input("river-selector", "value"), Input("main-tabs", "value"),
        Input("historical-tabs", "value"), Input("lamah-import-result", "data"),
        Input("catchment-area-water-selection-status", "children"),
        Input("stations-data", "data"),
        State("chart-viewer-dates", "start_date"), State("chart-viewer-dates", "end_date"),
        State("chart-viewer-context", "data"),
    )
    def dates(river, tab, subtab, _import, _selection, _stations, start, end, context):
        if tab != "historical" or subtab != "chart-viewer":
            return (no_update,) * 5
        gauges = selected_gauges(database, river)
        first, last = coverage(database, gauges)
        if first and (not context or context["river"] != river or not start or not end
                      or start > last or end < first):
            start = max(first, (date.fromisoformat(last) - timedelta(days=29)).isoformat())
            end = last
        elif first:
            start, end = max(first, start), min(last, end)
        else:
            start = end = None
        return first, last, start, end, {"river": river, "gauges": gauges}

    @app.callback(
        Output("chart-viewer-chart", "figure"), Output("chart-viewer-status", "children"),
        Input("chart-viewer-context", "data"),
        Input("chart-viewer-dates", "start_date"), Input("chart-viewer-dates", "end_date"),
        Input("river-selector", "value"),
    )
    def display(context, start, end, river):
        if not context or context["river"] != river:
            return figure(), "Choose Chart Viewer to load the selected river."
        # Read current selection rather than trusting IDs in browser storage.
        gauges = selected_gauges(database, river)
        if not gauges:
            return figure(), "Check water stations with imported LamaH data in Catchment Area."
        if not start or not end:
            return figure(), "Choose a date range. No range is available without imported readings."
        try:
            discharge, precipitation = measurements(database, gauges, start, end)
        except ValueError as exc:
            return figure(), str(exc)
        missing = []
        for gauge in gauges:
            for label, rows in (("discharge", discharge), ("precipitation", precipitation)):
                if not any(r["gauge_id"] == gauge["gauge_id"] and r["value"] is not None for r in rows):
                    missing.append(f"{gauge['name']} ({label})")
        status = f"{len(gauges)} checked gauges · Hourly UTC · Basin precipitation is ERA5-Land reanalysis."
        if missing:
            status += " No readings in this range: " + ", ".join(missing) + "."
        revision = f"{river}:{start}:{end}:" + ",".join(str(g["gauge_id"]) for g in gauges)
        return figure(gauges, discharge, precipitation, revision), status

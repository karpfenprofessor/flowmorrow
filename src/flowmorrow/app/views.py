"""Pure figure builders, also usable without a running Dash server."""

from collections import defaultdict
from datetime import date, datetime, timedelta

from dash import dcc, html
import plotly.graph_objects as go

from flowmorrow.providers.ehyd import regular_observations
from flowmorrow.rivers import get_river


PARAMETERS = {
    "discharge": ("Daily mean discharge", "m³/s"),
    "water_level": ("Daily mean water level", "cm"),
    "water_temperature": ("Mean water temperature", "°C"),
    "precipitation": ("Daily precipitation", "mm"),
    "air_temperature": ("Daily mean air temperature", "°C"),
    "air_temperature_min": ("Daily minimum air temperature", "°C"),
    "air_temperature_max": ("Daily maximum air temperature", "°C"),
    "snow_depth": ("Snow depth (automatic)", "cm"),
    "fresh_snow": ("Fresh snow (manual)", "cm"),
}
COLORS = {
    "water": "#0072B2",
    "weather": "#9333EA",
}
UNSELECTED_COLORS = {"water": "#dc2626", "weather": "#dc2626"}
SELECTED_MARKER_SIZE = 14
UNSELECTED_MARKER_SIZE = 10


def station_map_panel(graph_id="station-map", map_builder=None, class_name="panel",
                      selection_help="Change selections in the tables above."):
    """Shared station map styling, legend and attribution."""
    map_builder = map_builder or station_map
    return html.Section([
        html.H2("Catchment Area Map"),
        html.P("Selected water stations are blue; selected weather stations are purple. "
               "Unselected water and weather stations are smaller red circles. "
               "Colours do not indicate station health or data availability. "
                + selection_help, className="muted"),
        html.Ul([
            html.Li([
                html.Span(className="station-map-symbol",
                          style={"backgroundColor": color, "width": f"{size}px",
                                 "height": f"{size}px"}, **{"aria-hidden": "true"}),
                label,
            ]) for label, color, size in (
                ("Water · selected", COLORS["water"], SELECTED_MARKER_SIZE),
                ("Weather · selected", COLORS["weather"], SELECTED_MARKER_SIZE),
                ("Water · not selected", UNSELECTED_COLORS["water"], UNSELECTED_MARKER_SIZE),
                ("Weather · not selected", UNSELECTED_COLORS["weather"], UNSELECTED_MARKER_SIZE),
            )
        ], className="station-map-legend", **{"aria-label": "Station map legend"}),
        dcc.Graph(id=graph_id, figure=map_builder([], [], "gail"),
                  config={"displayModeBar": False}),
        html.P("Station data: eHYD / BMLUK; GeoSphere Austria (CC BY 4.0). Catchment: NGP 2021, "
               "BMLUK / Umweltbundesamt (CC BY 4.0). "
               "Map data: © OpenStreetMap contributors, SRTM. "
               "Map style: © OpenTopoMap (CC-BY-SA 3.0).",
               className="muted attribution"),
    ], className=class_name)


def station_map_style():
    return {
        "version": 8,
        "glyphs": "https://fonts.openmaptiles.org/{fontstack}/{range}.pbf",
        "sources": {
            "opentopomap": {
                "type": "raster",
                "tiles": ["https://a.tile.opentopomap.org/{z}/{x}/{y}.png"],
                "tileSize": 256,
                "maxzoom": 17,
                "attribution": 'Map data: © <a href="https://www.openstreetmap.org/copyright">'
                               'OpenStreetMap</a> contributors, SRTM | Map style: © '
                               '<a href="https://opentopomap.org">OpenTopoMap</a> '
                               '(<a href="https://creativecommons.org/licenses/by-sa/3.0/">'
                               "CC-BY-SA</a>)",
            },
        },
        "layers": [{"id": "opentopomap", "type": "raster", "source": "opentopomap"}],
    }


def restore_map_overlay(figure, relayout):
    """Keep the user's overlay choice during selection changes and discovery polls."""
    if relayout and relayout.get("map.layers") and figure.layout.updatemenus:
        layers = figure.layout.updatemenus[0].buttons[1].args[0]["map.layers"]
        figure.update_layout(map_layers=layers)
        figure.layout.updatemenus[0].active = 1 if layers else 0
    return figure


def station_map(stations, selected, river="gail", include_measurements=True, boundary=None):
    config = get_river(river)
    fig = go.Figure()
    for kind, status, color in [
        (kind, status, color) for status in ("not selected", "selected")
        for kind, color in COLORS.items()
    ]:
        group = [s for s in stations if s.get("kind", "water") == kind
                 and ("selected" if s["id"] in selected else "not selected") == status]
        if not group:
            continue
        hover = []
        for station in group:
            show_measurements = (include_measurements
                                 and station.get("measurement_details", True))
            station_status = (station["status"] if show_measurements else
                              "Closed" if station["closed"] else "Active")
            text = (f"Name: {station['name']}"
                    f"<br>ID: {station['id']}"
                    f"<br>Status: {station_status}")
            hover.append(text)
        fig.add_trace(go.Scattermap(
            lon=[s["lon"] for s in group], lat=[s["lat"] for s in group],
            mode="markers", name=f"{kind.capitalize()} · {status}",
            customdata=[s["id"] for s in group],
            marker={"color": color if status == "selected" else UNSELECTED_COLORS[kind],
                    "size": SELECTED_MARKER_SIZE if status == "selected" else UNSELECTED_MARKER_SIZE,
                    "symbol": "circle"},
            text=hover,
            hovertemplate="%{text}<extra></extra>",
        ))
    fig.update_layout(
        map={"style": station_map_style(), "center": {"lon": config.lon, "lat": config.lat},
             "zoom": config.zoom},
        margin={"l": 0, "r": 0, "t": 0, "b": 0}, height=420,
        uirevision=f"{river}-map", showlegend=False, clickmode="none",
    )
    layers = []
    if boundary is not None:
        for layer_type, color, opacity in (("fill", "#ec4899", 0.14), ("line", "#9333ea", 0.9)):
            layer = {
                "sourcetype": "geojson", "source": boundary, "type": layer_type,
                "color": color, "opacity": opacity, "below": "traces",
            }
            if layer_type == "line":
                layer["line"] = {"width": 2}
            layers.append(layer)
    fig.update_layout(updatemenus=[{
        "type": "dropdown", "direction": "down", "active": 0,
        "x": 0.99, "y": 0.99, "xanchor": "right", "yanchor": "top",
        "buttons": [
            {"label": "OpenTopoMap", "method": "relayout", "args": [{"map.layers": []}]},
            {"label": "OpenTopoMap + API Catchment Area" if boundary is not None else
                      "API Catchment Area (not saved yet)",
             "method": "relayout", "args": [{"map.layers": layers}]},
        ],
    }])
    return fig


def chart(rows, parameter, start, end):
    fig = go.Figure()
    groups = defaultdict(list)
    for row in rows:
        groups[row["id"]].append(row)
    for values in groups.values():
        meta = values[0]
        samples = regular_observations(
            [(r["day"] if isinstance(r["day"], date) else date.fromisoformat(r["day"]),
              r["value"]) for r in values], meta["frequency"])
        fig.add_trace(go.Scatter(
            x=[s[0] for s in samples], y=[s[1] for s in samples],
            mode="lines+markers" if meta["frequency"] == "monthly" else "lines",
            name=f"{meta['name']}"
                 + (f" · {meta['watercourse']}" if meta["watercourse"] else " · Weather")
                 + f" ({meta['frequency']})",
            connectgaps=False,
            hovertemplate="%{x|%Y-%m-%d}<br>%{y} " + meta["unit"] + "<extra>%{fullData.name}</extra>",
        ))
    title, unit = PARAMETERS[parameter]
    fig.update_layout(
        title=title, yaxis_title=unit, xaxis_title="Published observation date",
        xaxis={"range": [start, end]} if start and end else {},
        height=440, template="plotly_white", margin={"l": 55, "r": 20, "t": 55, "b": 55},
        legend={"orientation": "h", "y": -0.25},
        uirevision=f"{parameter}:{start}:{end}",
    )
    if not groups:
        fig.add_annotation(text="Select stations in the table above.<br>"
                           "No stored values for the current selection and date range.",
                           x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False)
    return fig


def prepared_chart(rows, left, right, start, end, revision="", empty_message=None,
                   frequency="daily", time_basis=""):
    """Plot the aligned snapshot as stored, including explicit null gaps."""
    fig = go.Figure()
    groups = defaultdict(list)
    for row in rows:
        groups[row["series_id"]].append(row)
    axis_units = {"y": [], "y2": []}
    for axis, selected in (("y", left or []), ("y2", right or [])):
        for sid in selected:
            values = groups.get(sid, [])
            if not values:
                continue
            meta = values[0]
            title = PARAMETERS.get(meta["parameter"], (meta["parameter"], ""))[0]
            if frequency == "hourly":
                title = title.replace("Daily mean ", "").replace("Daily ", "").capitalize()
            if meta["unit"] not in axis_units[axis]:
                axis_units[axis].append(meta["unit"])
            fig.add_trace(go.Scatter(
                x=[row["day"] for row in values], y=[row["value"] for row in values],
                mode="lines", yaxis=axis, connectgaps=False,
                name=f"{meta['station_name']} · {title} ({meta['unit']})"
                     + f" · {'left' if axis == 'y' else 'right'}",
                hovertemplate=("%{x|%Y-%m-%d %H:%M} " + time_basis if frequency == "hourly"
                               else "%{x|%Y-%m-%d}") + "<br>%{y} " + meta["unit"]
                              + "<extra>%{fullData.name}</extra>",
            ))
    chart_end = ((datetime.fromisoformat(end[:10]) + timedelta(days=1)).isoformat()
                 if frequency == "hourly" and end else end)
    fig.update_layout(
        title="Prepared measurements",
        xaxis_title=f"Published observation time · {time_basis}" if frequency == "hourly"
                    else "Published observation date",
        xaxis={"type": "date", "range": [start, chart_end], "autorange": False}
              if start and end else {"type": "date"},
        yaxis={"title": " / ".join(axis_units["y"]) or "Left axis"},
        yaxis2={"title": " / ".join(axis_units["y2"]) or "Right axis",
                "overlaying": "y", "side": "right", "showgrid": False},
        height=440, template="plotly_white", margin={"l": 55, "r": 65, "t": 55, "b": 55},
        legend={"orientation": "h", "y": -0.25},
        uirevision=f"{revision}:{start}:{end}",
    )
    if not fig.data:
        fig.add_annotation(
            text=empty_message or "Select prepared measurements for either axis.<br>"
                 "No prepared values for the current selection and date range.",
            x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False,
        )
    return fig

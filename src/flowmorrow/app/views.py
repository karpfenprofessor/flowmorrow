"""Pure figure builders, also usable without a running Dash server."""

from collections import defaultdict
from datetime import datetime, timedelta

from dash import dcc, html
import plotly.graph_objects as go

from flowmorrow.rivers import get_river
from flowmorrow.formatting import station_status


PARAMETERS = {
    "discharge": ("Discharge", "m³/s"),
    "water_level": ("Water level", "cm"),
    "water_temperature": ("Mean water temperature", "°C"),
    "precipitation": ("Precipitation", "mm"),
    "air_temperature": ("Air temperature", "°C"),
    "air_temperature_min": ("Minimum air temperature", "°C"),
    "air_temperature_max": ("Maximum air temperature", "°C"),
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
LAMAH_B_PURPLES = ("#3B0F70", "#6A2CB0", "#9A58D0", "#C59AF0", "#EAD9FF")
LAMAH_A_PURPLE = "#54278F"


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
        html.P("Use the menu in the upper-right to switch overlays. By default, LamaH B "
               "shows the incremental drainage areas between gauges, shaded from dark "
               "purple at headwaters to pale lavender downstream. LamaH A shows each "
               "gauge’s full upstream catchment in dark purple; these areas can overlap. "
               "Both overlays show only loaded basins matched to checked water stations "
               "in the selected river. You can also show the saved official catchment "
               "boundary or use OpenTopoMap on its own.",
               className="muted"),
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
                "LamaH-CE A/B basins: Klingler et al. (2021), CC BY-SA 4.0. "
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
    if relayout and "map.layers" in relayout and figure.layout.updatemenus:
        old_layers = relayout["map.layers"]
        active = 0
        if old_layers:
            source = old_layers[0].get("source", {})
            active = 1
            if isinstance(source, dict) and source.get("type") == "FeatureCollection":
                active = 3 if source.get("basin_type") == "A" else 2
        layers = figure.layout.updatemenus[0].buttons[active].args[0]["map.layers"]
        figure.update_layout(map_layers=layers)
        figure.layout.updatemenus[0].active = active
    return figure


def station_map(stations, selected, river="gail", include_measurements=True, boundary=None,
                basins=None, basins_a=None):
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
            display_status = (station["status"] if show_measurements else
                              station_status(station))
            text = (f"Name: {station['name']}"
                    f"<br>ID: {station['id']}"
                    f"<br>Status: {display_status}")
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
        margin={"l": 0, "r": 0, "t": 0, "b": 0}, height=550,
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
    def polygon_layers(source, basin_type):
        if source is None:
            return []
        is_b = basin_type == "B"
        palette = LAMAH_B_PURPLES if is_b else (LAMAH_A_PURPLE,)
        maximum = source.get("hierarchy_max", 1)
        groups = defaultdict(list)
        for feature in source["features"]:
            order = feature["properties"].get("lamah_order")
            index = (round((order - 1) / max(maximum - 1, 1) * (len(palette) - 1))
                     if is_b and order is not None else 0)
            groups[index].append(feature)
        # Keep an empty source so overlay choice survives deselecting all stations.
        if not groups:
            groups[0] = []
        fills = [
            {"sourcetype": "geojson",
             "source": {**source, "features": features}, "type": "fill",
             "color": palette[index], "opacity": 0.60 if is_b else 0.32, "below": "traces"}
            for index, features in sorted(groups.items())
        ]
        return fills + [
            {"sourcetype": "geojson", "source": source, "type": "line",
             "color": palette[0], "opacity": 1.0 if is_b else 0.9,
             "line": {"width": 1.5 if is_b else 2}, "below": "traces"},
        ]
    fig.update_layout(updatemenus=[{
        "type": "dropdown", "direction": "down", "active": 2,
        "x": 0.99, "y": 0.99, "xanchor": "right", "yanchor": "top",
        "buttons": [
            {"label": "OpenTopoMap", "method": "relayout", "args": [{"map.layers": []}]},
            {"label": "OpenTopoMap + API Catchment Area" if boundary is not None else
                      "API Catchment Area (not saved yet)",
             "method": "relayout", "args": [{"map.layers": layers}]},
            {"label": "LamaH B Basins (selected stations)",
             "method": "relayout",
              "args": [{"map.layers": polygon_layers(basins, "B")}]},
            {"label": "LamaH A Basins (selected stations)",
             "method": "relayout",
              "args": [{"map.layers": polygon_layers(basins_a, "A")}]},
        ],
    }])
    fig.update_layout(map_layers=fig.layout.updatemenus[0].buttons[2].args[0]["map.layers"])
    return fig


def prepared_chart(rows, left, right, start, end, revision="", empty_message=None,
                   time_basis=""):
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
            if meta["unit"] not in axis_units[axis]:
                axis_units[axis].append(meta["unit"])
            fig.add_trace(go.Scatter(
                x=[row["day"] for row in values], y=[row["value"] for row in values],
                mode="lines", yaxis=axis, connectgaps=False,
                name=f"{meta['station_name']} · {title} ({meta['unit']})"
                     + f" · {'left' if axis == 'y' else 'right'}",
                hovertemplate=("%{x|%Y-%m-%d %H:%M} " + time_basis) + "<br>%{y} " + meta["unit"]
                              + "<extra>%{fullData.name}</extra>",
            ))
    chart_end = ((datetime.fromisoformat(end[:10]) + timedelta(days=1)).isoformat() if end else end)
    fig.update_layout(
        title="Prepared measurements",
        xaxis_title=f"Published observation time · {time_basis}",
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

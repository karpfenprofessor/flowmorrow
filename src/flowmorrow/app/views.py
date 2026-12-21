"""Pure figure builders, also usable without a running Dash server."""

from collections import defaultdict
from datetime import date

import plotly.graph_objects as go

from flowmorrow.providers.ehyd import regular_observations
from flowmorrow.rivers import get_river


PARAMETERS = {
    "discharge": ("Daily mean discharge", "m³/s"),
    "water_level": ("Daily mean water level", "cm"),
    "water_temperature": ("Mean water temperature", "°C"),
}
COLORS = {"selected": "#238636", "excluded": "#c24132"}


def station_map(stations, selected, river="gail"):
    config = get_river(river)
    fig = go.Figure()
    for status, color in COLORS.items():
        group = [s for s in stations
                  if ("selected" if s["id"] in selected else "excluded") == status]
        if not group:
            continue
        fig.add_trace(go.Scattermap(
            lon=[s["lon"] for s in group], lat=[s["lat"] for s in group],
            mode="markers", name=status.capitalize(),
            customdata=[s["id"] for s in group],
            marker={"color": color, "size": 11},
            text=[
                f"{s['name']} · {s['watercourse']}<br>HZB {s['id']}"
                f"{' · closed' if s['closed'] else ''}<br>"
                f"Discharge: {s['first_discharge'] or '—'} → {s['last_discharge'] or '—'}"
                f"<br>Selection: {'selected' if s['id'] in selected else 'excluded'}"
                f"<br>Status: {s['status']}" for s in group
            ],
            hovertemplate="%{text}<extra></extra>",
        ))
    fig.update_layout(
        map={"style": "open-street-map", "center": {"lon": config.lon, "lat": config.lat},
             "zoom": config.zoom},
        margin={"l": 0, "r": 0, "t": 0, "b": 0}, height=420,
        uirevision=f"{river}-map", legend={"orientation": "h"}, clickmode="none",
    )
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
            name=f"{meta['name']} · {meta['watercourse']} ({meta['frequency']})",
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

"""Pure figure builders, also usable without a running Dash server."""

from collections import defaultdict
from datetime import date

import plotly.graph_objects as go

from flowmorrow.providers.ehyd import regular_observations


PARAMETERS = {
    "discharge": ("Daily mean discharge", "m³/s"),
    "water_level": ("Daily mean water level", "cm"),
    "water_temperature": ("Mean water temperature", "°C"),
}
COLORS = {"excluded": "#c24132", "synced": "#087f8c", "failed": "#a65bba",
          "unavailable": "#8a94a0", "unsynced": "#d99a24"}


def station_map(stations, selected):
    fig = go.Figure()
    for status, color in COLORS.items():
        group = [s for s in stations
                 if ("excluded" if not s["sync_enabled"] else s["status"]) == status]
        if not group:
            continue
        fig.add_trace(go.Scattermap(
            lon=[s["lon"] for s in group], lat=[s["lat"] for s in group],
            mode="markers", name=status.capitalize(),
            customdata=[s["id"] for s in group],
            marker={"color": color, "size": [18 if s["id"] in selected else 11 for s in group]},
            text=[
                f"{s['name']} · {s['watercourse']}<br>HZB {s['id']}"
                f"{' · closed' if s['closed'] else ''}<br>"
                f"Discharge: {s['first_discharge'] or '—'} → {s['last_discharge'] or '—'}"
                f"<br>Sync: {'enabled' if s['sync_enabled'] else 'excluded'}"
                f"<br>Status: {s['status']}" for s in group
            ],
            hovertemplate="%{text}<extra></extra>",
        ))
    fig.update_layout(
        map={"style": "open-street-map", "center": {"lon": 13.25, "lat": 46.64}, "zoom": 8},
        margin={"l": 0, "r": 0, "t": 0, "b": 0}, height=420,
        uirevision="gail-map", legend={"orientation": "h"},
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
        fig.add_annotation(text="Select stations on the map or in the selector.<br>"
                           "No stored values for the current selection and date range.",
                           x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False)
    return fig

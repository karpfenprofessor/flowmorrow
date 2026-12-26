"""Catchment station metadata, saved selections and local hourly coverage."""

import json

from dash import dash_table

from flowmorrow.formatting import measurement_label, station_status


def station_table_layout(weather=False, table_id=None):
    """Shared catalogue styling, with additional LamaH metadata for water."""
    columns = [
        ("Station", "name"), ("GeoSphere ID" if weather else "HZB ID", "station_id"),
        ("History / elevation" if weather else "Watercourse", "watercourse"),
        ("Official status", "official_status"), ("Catalogue", "catalogue"),
        ("Stored measurements", "measurements"),
        ("Stored coverage", "downloaded_measurements"),
        ("Measurement completeness", "measurement_completeness"),
        ("Last successful import (UTC)", "last_success"),
    ]
    if not weather:
        columns[2:2] = [("LamaH ID", "lamah_id"),
                        ("Next Downstream Station", "lamah_downstream")]
    measurement_help = {
        "measurements": "Hourly inputs stored locally, including LamaH discharge and B basin reanalysis.",
        "downloaded_measurements": "First and last stored non-missing hourly timestamps per series. "
                                   "Gaps may exist; timestamps retain the series' time basis. LamaH B "
                                   "weather coverage requires all 15 variables to be present in a row.",
        "measurement_completeness": "Expected hours between first and last non-missing timestamps, "
                                   "inclusive. Missing includes null values and absent hours.",
        "last_success": "When the last successful import finished (UTC), not the latest reading.",
    }
    return dash_table.DataTable(
        id=table_id or f"catchment-area-{'weather' if weather else 'water'}-stations-table",
        columns=[{"name": name, "id": key,
                  "type": "numeric" if key == "lamah_id" else "text"}
                 for name, key in columns],
        data=[], row_selectable="multi", selected_row_ids=[], selected_rows=[],
        tooltip_header={
            "station_id": "Station identifier used by GeoSphere Austria." if weather else
                          "Station identifier used by eHYD.",
            "watercourse": "Combined histories join station records. Do not select both a combined "
                           "history and its components. Elevation is in metres." if weather else
                           "Station watercourse.",
            "official_status": "Provider status: active, closed (water), inactive (weather), "
                               "or unknown when weather activity is not supplied. "
                               "Not whether historical measurements are available.",
            "catalogue": "Whether the station has an available provider catalogue entry.",
            **measurement_help,
            "lamah_id": "LamaH-CE gauge ID, linked when loading B basins or importing "
                        "measurements. Stations without an ID cannot be selected and are "
                        "shaded light red. Default row order is ascending ID, with unmatched "
                        "stations last.",
            "lamah_downstream": "Immediate downstream water station in the LamaH B basin "
                                "network, with its LamaH ID when matched. Unmatched links "
                                "appear as —.",
        },
        tooltip_delay=200, tooltip_duration=None, sort_action="native",
        page_action="none", cell_selectable=False,
        style_table={"overflowX": "auto"},
        style_cell={"textAlign": "left", "fontFamily": "inherit", "fontSize": 12,
                    "padding": "9px", "whiteSpace": "normal", "height": "auto",
                    "minWidth": "90px", "maxWidth": "260px"},
        style_header={"fontWeight": "600", "backgroundColor": "#edf3f6"},
        style_cell_conditional=[
            {"if": {"column_id": column}, "whiteSpace": "pre-line",
             "minWidth": "280px", "maxWidth": "360px"}
            for column in ("downloaded_measurements", "measurement_completeness")
        ],
    )


def station_measurement_fields(station):
    return {
        "measurements": station["measurements"] or "No imported hourly data",
        "downloaded_measurements": "\n".join(
            f"{measurement_label(series)}: "
            + (f"{series['first_day']} → {series['last_day']}"
               if series["first_day"] else "No valid readings")
            for series in station.get("downloaded_measurements", [])
        ) or "None imported",
        "measurement_completeness": "\n".join(
            f"{measurement_label(series)}: "
            + (f"{series['expected_values']:,} expected · "
               f"{series['missing_values']:,} missing ({series['missing_percentage']:.1f}%)"
               if series["expected_values"] is not None else "No valid readings")
            for series in station.get("downloaded_measurements", [])
        ) or "None imported",
        "last_success": station["last_success"] or "—",
    }


def downstream_station_label(station):
    name = station.get("lamah_downstream_name")
    if name is None:
        return "—"
    basin_id = station.get("lamah_downstream_lamah_id")
    return f"{name} · LamaH ID {basin_id}" if basin_id is not None else name


def station_rows(stations, measurement_formatter=station_measurement_fields):
    rows = [{
        "id": f"{s['river_id']}:{s['id']}", "station_id": s["id"].removeprefix("geosphere:"),
        "name": s["name"], "watercourse": weather_description(s) if s.get("kind") == "weather"
                                        else s["watercourse"],
        "official_status": station_status(s),
        "catalogue": "Available" if s["catalog_available"] else "Unavailable",
        "lamah_id": s.get("lamah_id"),
        "lamah_downstream": downstream_station_label(s),
        **measurement_formatter(s),
    } for s in stations]
    saved = sorted(f"{s['river_id']}:{s['id']}" for s in stations if s["selected"])
    ids = [row["id"] for row in rows]
    return rows, saved, [i for i, sid in enumerate(ids) if sid in saved]


def selected_station_ids(selected, river):
    """Namespaced row IDs prevent stale checkbox callbacks crossing rivers."""
    prefix = f"{river}:"
    if any(not value.startswith(prefix) for value in (selected or [])):
        return None
    return sorted(value[len(prefix):] for value in (selected or []))


def weather_description(station):
    metadata = json.loads(station["metadata"])
    group = metadata.get("group_id")
    history = ("Combined history" if metadata.get("type") == "COMBINED" else
               f"Component of {group}" if group is not None else "Individual station")
    return f"{history} · {metadata.get('altitude', '—')} m"

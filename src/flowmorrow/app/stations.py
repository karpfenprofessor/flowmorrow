"""Station catalogue tables shared by Historical Measurements views."""

import json

from dash import dash_table

from flowmorrow.formatting import measurement_label


def station_table_layout(weather=False, table_id=None, hourly=False, selectable=True):
    """Keep shared catalogues' layout, coverage columns and styling identical."""
    columns = [
        ("Station", "name"), ("GeoSphere ID" if weather else "HZB ID", "station_id"),
        ("History / elevation" if weather else "Watercourse", "watercourse"),
        ("Official status", "official_status"), ("Catalogue", "catalogue"),
        ("Available measurements", "measurements"),
        ("Downloaded measurements", "downloaded_measurements"),
        ("Measurement completeness", "measurement_completeness"),
        ("Last successful sync (UTC)", "last_success"),
    ]
    if hourly:
        measurement_help = {
            "measurements": "Hourly measurement types successfully stored in the database.",
            "downloaded_measurements": "First and last stored non-missing hourly timestamps per series, "
                                       "in UTC for weather; discharge retains the source file's "
                                       "unspecified wall-clock times. Gaps may exist.",
            "measurement_completeness": "Expected hours between the first and last stored non-missing "
                                        "timestamps, inclusive. Missing includes null values and absent "
                                        "hours. Percentage = missing / expected × 100.",
            "last_success": "When the last successful hourly import or weather chunk finished (UTC), "
                             "not the timestamp of the latest measurement.",
        }
    else:
        measurement_help = {
            "measurements": "Provider-supported daily parameters; some may have no readings at this "
                            "station. Actual coverage is shown after download." if weather else
                            "Measurement types found during station discovery; "
                            "these may not have been downloaded yet.",
            "downloaded_measurements": "First and last stored non-missing measurement dates per series; "
                                      "gaps may exist within this range. Not downloaded means no "
                                      "non-missing values are stored.",
            "measurement_completeness": "Expected calendar days or months between the first and last "
                                       "stored non-missing dates, inclusive. Missing includes null "
                                       "values and absent dates within that range. "
                                       "Percentage = missing / expected × 100.",
            "last_success": "When the last successful download finished (UTC), "
                            "not the date of the latest measurement.",
        }
    selection = ({"row_selectable": "multi", "selected_row_ids": [], "selected_rows": []}
                 if selectable else {"row_selectable": False})
    return dash_table.DataTable(
        id=table_id or ("weather-stations-table" if weather else "sync-stations-table"),
        columns=[{"name": name, "id": key} for name, key in columns],
        data=[], **selection,
        tooltip_header={
            "station_id": "Station identifier used by GeoSphere Austria." if weather else
                          "Station identifier used by eHYD.",
            "watercourse": "Combined histories join station records. Do not select both a combined "
                           "history and its components. Elevation is in metres." if weather else
                           "Station watercourse.",
            "official_status": "Whether the station is active or closed, not whether "
                               "historical measurements are available.",
            "catalogue": "Whether the station has an available provider catalogue entry.",
            **measurement_help,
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


def daily_measurement_fields(station):
    return {
        "measurements": station["measurements"] or "None offered / not verified",
        "downloaded_measurements": "\n".join(
            f"{measurement_label(series)}: "
            + (f"{series['first_day']} → {series['last_day']}"
               if series["first_day"] else "Not downloaded")
            for series in station.get("downloaded_measurements", [])
        ) or "None downloaded",
        "measurement_completeness": "\n".join(
            f"{measurement_label(series)}: "
            + (f"{series['expected_values']:,} expected · "
               f"{series['missing_values']:,} missing ({series['missing_percentage']:.1f}%)"
               if series["expected_values"] is not None else "Not downloaded")
            for series in station.get("downloaded_measurements", [])
        ) or "None downloaded",
        "last_success": station["last_success"] or "—",
    }


def station_measurement_fields(station):
    fields = daily_measurement_fields(station)
    if not station["measurements"]:
        fields["measurements"] = "No imported hourly data"
    if not station["downloaded_measurements"]:
        fields["downloaded_measurements"] = "None imported"
        fields["measurement_completeness"] = "None imported"
    else:
        for field in ("downloaded_measurements", "measurement_completeness"):
            fields[field] = fields[field].replace("Not downloaded", "No valid readings")
    return fields


def empty_measurement_fields(_station):
    """Leave measurement columns blank until that frequency's backend supplies them."""
    return {
        "measurements": "",
        "downloaded_measurements": "",
        "measurement_completeness": "",
        "last_success": "",
    }


def station_rows(stations, measurement_formatter=daily_measurement_fields):
    rows = [{
        "id": f"{s['river_id']}:{s['id']}", "station_id": s["id"].removeprefix("geosphere:"),
        "name": s["name"], "watercourse": weather_description(s) if s.get("kind") == "weather"
                                        else s["watercourse"],
        "official_status": "Closed" if s["closed"] else "Active",
        "catalogue": "Available" if s["catalog_available"] else "Unavailable",
        **measurement_formatter(s),
    } for s in stations]
    saved = sorted(f"{s['river_id']}:{s['id']}" for s in stations if s["sync_enabled"])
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

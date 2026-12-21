"""Sync history presentation using existing run and item metadata."""

from collections import defaultdict
from datetime import datetime
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from dash import html

from flowmorrow.app.views import PARAMETERS


STATUS_LABELS = {
    "success": "Successful", "partial": "Partial", "failed": "Failed",
    "running": "Running", "interrupted": "Interrupted", "unavailable": "Unavailable",
}


def timestamp(value):
    return value[:19].replace("T", " ") if value else "—"


def duration(start, end, running=False):
    if not end:
        return "In progress" if running else "—"
    try:
        seconds = max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()))
    except (TypeError, ValueError):
        return "—"
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {seconds}s" if hours else (
        f"{minutes}m {seconds}s" if minutes else f"{seconds}s")


def badge(status):
    return html.Span(STATUS_LABELS.get(status, status or "Unknown"),
                     className=f"history-badge history-{status or 'unknown'}")


def number(value):
    return f"{value:,}" if value is not None else "—"


def total(items, field):
    values = [i[field] for i in items if i[field] is not None]
    return sum(values) if values else None


def measurement(item):
    if not item["series_id"]:
        return "Catalogue check"
    parameter = item.get("parameter")
    title = PARAMETERS.get(parameter, (parameter or item["series_id"], ""))[0]
    return " · ".join(str(x) for x in (title, item.get("frequency"), item.get("unit")) if x)


def technical_details(item):
    url = item.get("url")
    source = (html.A(url, href=url, target="_blank", rel="noopener noreferrer")
              if url and urlsplit(url).scheme in ("http", "https") else url or "—")
    archive = item.get("archive_path")
    return html.Details([
        html.Summary("Technical details"),
        html.Dl([
            html.Dt("Source URL"), html.Dd(source),
            html.Dt("Series ID"), html.Dd(item["series_id"] or "—"),
            html.Dt("Archive filename"),
            html.Dd(PureWindowsPath(archive).name if archive else "—"),
            html.Dt("Checksum (SHA-256)"), html.Dd(item.get("checksum") or "—"),
        ]),
        html.P("Only the latest successful archive is retained; older files may no longer exist.",
               className="muted"),
    ], className="history-technical", key=f"technical-{item['id']}", open=False,
        **{"data-history-key": f"technical-{item['id']}"})


def item_row(item):
    downloaded = bool(item["series_id"])
    return html.Tr([
        html.Td([html.Strong(item.get("station_name") or item["station_id"]),
                 html.Div(
                     f"GeoSphere {item['station_id'].split(':')[-1]}"
                     if item["station_id"].startswith("geosphere:") else f"HZB {item['station_id']}",
                     className="muted")]),
        html.Td(measurement(item)),
        html.Td(badge(item["status"])),
        html.Td([timestamp(item["started_at"]),
                 html.Div(f"Finished: {timestamp(item['finished_at'])}", className="muted"),
                 html.Div(duration(item["started_at"], item["finished_at"],
                                   item["status"] == "running"))]),
        *[html.Td(number(item[field]) if downloaded else "—", className="history-number")
          for field in ("row_count", "inserted", "updated")],
        html.Td([
            html.Div(item["error"], className="history-error") if item["error"] else None,
            technical_details(item),
        ]),
    ], key=item["id"])


def history_view(runs, items):
    """Return disclosure summary and keyed run cards; never change disclosure state."""
    summary = [html.Span("Sync history", className="history-title")]
    if not runs:
        summary.append(html.Span("No syncs yet", className="muted"))
        return summary, html.P("No sync history yet. Check stations, then download station data.",
                               className="muted")
    latest = runs[0]
    summary.extend([html.Span("Last sync:", className="muted"), badge(latest["status"]),
                    html.Span(f"{timestamp(latest['started_at'])} UTC", className="muted")])
    grouped = defaultdict(list)
    for item in items:
        grouped[item["run_id"]].append(item)
    cards = []
    for run in runs:
        entries = grouped[run["id"]]
        downloads = [i for i in entries if i["series_id"]]
        stations = {i["station_id"] for i in entries}
        completed_stations = stations - {i["station_id"] for i in entries if i["status"] == "running"}
        metrics = [
            f"{len(completed_stations)} stations processed",
            f"{sum(i['status'] == 'success' for i in downloads)} series imported",
            f"{number(total(downloads, 'inserted'))} new",
            f"{number(total(downloads, 'updated'))} revised",
            f"{sum(i['status'] == 'failed' for i in entries)} failures",
        ]
        cards.append(html.Details([
            html.Summary([
                html.Span(f"{timestamp(run['started_at'])} UTC", className="history-start"),
                badge(run["status"]),
                html.Span(duration(run["started_at"], run["finished_at"],
                                   run["status"] == "running"), className="muted"),
                html.Span(" · ".join(metrics), className="history-metrics"),
            ]),
            html.Div([
                html.P(run["message"] or "No summary available.", className="history-message"),
                html.P(f"Finished (UTC): {timestamp(run['finished_at'])}", className="muted"),
                html.Div(html.Table([
                    html.Thead(html.Tr([html.Th(label) for label in (
                        "Station", "Measurement / step", "Result", "Timing (UTC)",
                        "Rows parsed", "New", "Revised", "Errors / source",
                    )])),
                    html.Tbody([item_row(item) for item in entries]),
                ]), className="history-table-wrap") if entries else
                html.P("No item details recorded for this run.", className="muted"),
            ], className="history-run-body"),
        ], className="history-run", key=run["id"], open=False,
            **{"data-history-key": f"run-{run['id']}"}))
    return summary, [
        html.P("Latest 20 runs, newest first. Counts describe recorded sync items, not stored coverage. "
               "Catalogue checks are separate from measurement downloads. — means not available.",
               className="muted"),
        *cards,
    ]

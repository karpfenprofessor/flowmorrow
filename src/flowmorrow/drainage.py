"""Manually curated next-downstream gauge links, scoped to each catchment.

Keys and targets are eHYD/HZB station IDs, not station names or display order.
None marks the terminal gauge in the configured network, not the physical
catchment outlet. An absent station or catchment has not been mapped.
Links describe connectivity only, not travel times or discharge aggregation.
"""

from flowmorrow.rivers import get_river


DRAINAGE = {
    "gail": {
        "212613": "212647",  # Maria Luggau-Moos -> Mauthen
        "212647": "212670",  # Mauthen -> Rattendorf
        "212670": "212753",  # Rattendorf -> Nötsch
        "212753": "212787",  # Nötsch -> Federaun
        "212761": "212787",  # Thörl (Gailitz) -> Federaun, joining below Nötsch
        "212787": None,      # Federaun: terminal configured gauge
    },
}


def get_drainage(river_id):
    """Return a copy of a river's links; an unmapped river has no links.

    Check station membership before interpreting a None target: an absent
    station means unknown connectivity, not a terminal gauge.
    """
    get_river(river_id)
    return DRAINAGE.get(river_id, {}).copy()


def upstream_gauges(river_id, target):
    """Return all configured ancestors, not just immediate tributaries."""
    links = get_drainage(river_id)
    if target not in links:
        raise ValueError("This target has no configured drainage mapping.")
    found = set()
    pending = [target]
    while pending:
        downstream = pending.pop()
        for station, destination in links.items():
            if destination == downstream:
                if station == target or station in found:
                    raise ValueError("Drainage configuration contains a cycle.")
                found.add(station)
                pending.append(station)
    return sorted(found)

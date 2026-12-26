"""Read-only, river-scoped access to imported chart measurements."""

from datetime import date, datetime, time, timedelta

from flowmorrow.rivers import get_river


def selected_gauges(database, river):
    """Only active, checked water stations with an imported gauge mapping."""
    get_river(river)
    return database.query("""
        SELECT s.id, s.name, g.gauge_id
        FROM stations s
        JOIN river_stations rs ON rs.station_id=s.id
        JOIN hourly_station_selections hs
          ON hs.station_id=s.id AND hs.river_id=rs.river_id
        JOIN lamah_gauges g ON g.station_id=s.id
        WHERE rs.river_id=? AND s.kind='water' AND s.catalog_available
        ORDER BY g.gauge_id
    """, [river])


def coverage(database, gauges):
    if not gauges:
        return None, None
    ids = [g["gauge_id"] for g in gauges]
    row = database.query("""
        SELECT min(observed_at) AS first_at, max(observed_at) AS last_at FROM (
            SELECT observed_at FROM lamah_discharge_hourly
            WHERE gauge_id IN (SELECT unnest(?)) AND qobs IS NOT NULL
            UNION ALL
            SELECT observed_at FROM lamah_b_weather_hourly
            WHERE gauge_id IN (SELECT unnest(?)) AND prec IS NOT NULL
        )
    """, [ids, ids])[0]
    return tuple(row[key].date().isoformat() if row[key] else None
                 for key in ("first_at", "last_at"))


def measurements(database, gauges, start, end):
    """Inclusive UTC calendar dates; do not aggregate, interpolate or modify data."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise ValueError("Start date must not be after end date.")
    if not gauges:
        return [], []
    bounds = [datetime.combine(first, time()), datetime.combine(last + timedelta(days=1), time())]
    ids = [g["gauge_id"] for g in gauges]
    return tuple(database.query(f"""
        SELECT gauge_id, observed_at, {column} AS value FROM {table}
        WHERE gauge_id IN (SELECT unnest(?)) AND observed_at >= ? AND observed_at < ?
        ORDER BY gauge_id, observed_at
    """, [ids, *bounds]) for table, column in (
        ("lamah_discharge_hourly", "qobs"), ("lamah_b_weather_hourly", "prec")))

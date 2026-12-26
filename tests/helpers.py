"""Local catalogue and source-table fixtures; never call measurement APIs."""


def station(sid="1"):
    return dict(id=sid, name=f"Station {sid}", watercourse="Tributary",
                lon=13.0, lat=46.6, metadata={})


def weather_station(sid=1, **overrides):
    return dict(
        id=f"geosphere:{sid}", name=f"Weather {sid}", kind="weather", provider="geosphere",
        watercourse="", lon=13.0, lat=46.6,
        metadata=dict(dict(id=sid, name=f"Weather {sid}", type="INDIVIDUAL", group_id=None,
                           altitude=1000, is_active=True, lon=13.0, lat=46.6), **overrides),
    )


def series(sid="1"):
    return dict(id=f"{sid}:discharge:hourly", station_id=sid, parameter="discharge", unit="m³/s")


def seed_series(database, station_id, measurements):
    legacy_sources(database)
    for measurement in measurements:
        database.execute("""
            INSERT INTO hourly_series (id, station_id, parameter, unit, time_basis)
            VALUES (?, ?, ?, ?, 'UTC')
        """, [measurement["id"], station_id, measurement["parameter"],
              measurement["unit"]])


class FakeClient:
    def discover(self, river="gail"):
        return [station(), station("2")]

    def close(self):
        pass


def callback(app, output):
    return next(value["callback"].__wrapped__ for key, value in app.callback_map.items()
                if output in key)


def find(component, target):
    if getattr(component, "id", None) == target:
        return component
    children = getattr(component, "children", [])
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        result = find(child, target)
        if result is not None:
            return result
    return None


def model_component_app(database, discovery_manager=None):
    """Mount retained model components for isolated tests, not the shipped app."""
    from flowmorrow.app import create_app
    from flowmorrow.app import training, evaluation

    app = create_app(database, discovery_manager)
    tabs = find(app.layout, "model-tabs").children
    for tab, module in zip(tabs[1:], (training, evaluation)):
        tab.children = [module.layout()]
        if module is evaluation:
            module.register_callbacks(app, database)
    return app


def legacy_sources(database):
    """Explicit old-installation fixture; these tables are not created by the app."""
    database.execute("""
        CREATE TABLE IF NOT EXISTS hourly_series (
            id VARCHAR PRIMARY KEY, station_id VARCHAR, parameter VARCHAR, unit VARCHAR,
            last_success VARCHAR, time_basis VARCHAR DEFAULT 'unspecified wall-clock'
        );
        CREATE TABLE IF NOT EXISTS hourly_observations (
            series_id VARCHAR, observed_at TIMESTAMP, value DOUBLE, original_value VARCHAR,
            ckhs VARCHAR, qceq VARCHAR, qcol VARCHAR, quality_flag VARCHAR,
            PRIMARY KEY (series_id, observed_at)
        );
    """)


def legacy_preparation_columns(database):
    """Recreate metadata removed by the lean snapshot migration."""
    from flowmorrow.storage.hourly_migration import LEAN_MIGRATION

    database.execute("""
        ALTER TABLE prepared_measurements ADD COLUMN source_first_at TIMESTAMP;
        ALTER TABLE prepared_measurements ADD COLUMN source_last_at TIMESTAMP;
        ALTER TABLE prepared_measurements ADD COLUMN time_basis VARCHAR;
        ALTER TABLE prepared_observations ADD COLUMN quality_flag VARCHAR;
        ALTER TABLE prepared_observations ADD COLUMN source_value DOUBLE;
        ALTER TABLE prepared_observations ADD COLUMN original_value VARCHAR;
        ALTER TABLE prepared_observations ADD COLUMN fill_method VARCHAR;
        ALTER TABLE prepared_observations ADD COLUMN donor_station_ids VARCHAR[];
    """)
    database.execute("DELETE FROM app_migrations WHERE id=?", [LEAN_MIGRATION])


def lamah_preparation_fixture(database):
    """Three connected checked gauges plus a disconnected gauge; no live IO."""
    database.save_stations([station(str(i)) for i in range(1, 5)], "gail")
    database.save_stations([station("1")], "isel")
    database.execute("""
        UPDATE stations SET lamah_id=CAST(id AS INTEGER) * 10,
            lamah_upstream_station_ids=CASE id WHEN '1' THEN '["2"]'
                WHEN '2' THEN '["3"]' ELSE '[]' END,
            lamah_downstream_station_id=CASE id WHEN '2' THEN '1' WHEN '3' THEN '2' END;
        INSERT INTO lamah_gauges VALUES (10, '1'), (20, '2'), (30, '3'), (40, '4');
        INSERT INTO lamah_import_runs (id, river_id, status, finished_at)
            VALUES ('import', 'gail', 'success', '2024-01-02');
    """)
    database.apply_selection(["1", "2", "3", "4"], "gail")
    database.apply_selection(["1"], "isel")
    for gauge in (10, 20, 30, 40):
        for kind in ("discharge", "weather"):
            database.execute("""
                INSERT INTO lamah_import_files (run_id, gauge_id, kind, source_path, sha256)
                VALUES ('import', ?, ?, ?, 'fixture-checksum')
            """, [gauge, kind, f"{kind}/ID_{gauge}.csv"])
        for hour in range(6):
            if not (gauge == 10 and hour == 3) and not (gauge == 20 and hour in (0, 5)):
                database.execute("""
                    INSERT INTO lamah_discharge_hourly
                        (gauge_id, observed_at, qobs, ckhs, qceq, qcol, import_run_id)
                    VALUES (?, ?, ?, '1', '2', '3', 'import')
                """, [gauge, f"2024-01-01 {hour:02}:00:00",
                      None if gauge == 10 and hour == 2 else float(hour)])
            database.execute("""
                INSERT INTO lamah_b_weather_hourly
                    (gauge_id, observed_at, prec, "2m_temp", swe, import_run_id)
                VALUES (?, ?, ?, ?, ?, 'import')
            """, [gauge, f"2024-01-01 {hour:02}:00:00", float(hour),
                  None if hour == 1 else -2.0 + hour, None if hour == 3 else 25.0])


def fixture_drainage(test):
    """Synthetic test-only topology; production has no application-curated links."""
    from unittest.mock import patch

    context = patch.dict("flowmorrow.drainage.DRAINAGE", {
        "gail": {"212613": "212647", "212647": "212670", "212670": "212753",
                 "212753": "212787", "212761": "212787", "212787": None},
    }, clear=True)
    context.start()
    test.addCleanup(context.stop)


def lamah_training_fixture(database):
    """A saved 719-hour LamaH B snapshot built through real preparation."""
    lamah_preparation_fixture(database)
    database.execute("""
        INSERT INTO lamah_discharge_hourly
            (gauge_id, observed_at, qobs, ckhs, qceq, qcol, import_run_id)
        SELECT gauge, TIMESTAMP '2024-01-01' + h * INTERVAL '1 hour',
            gauge + h * 0.01 + sin(h / 12.0), '1', '2', '3', 'import'
        FROM unnest([10,20,30]) g(gauge) CROSS JOIN range(6,720) t(h);
        INSERT INTO lamah_b_weather_hourly
            (gauge_id, observed_at, prec, "2m_temp", swe, import_run_id)
        SELECT gauge, TIMESTAMP '2024-01-01' + h * INTERVAL '1 hour',
            1.0, 5 + sin(h / 24.0), 25 + sin(h / 48.0), 'import'
        FROM unnest([10,20,30]) g(gauge) CROSS JOIN range(6,720) t(h);
    """)
    ids = ["lamah:10:qobs", "lamah:20:qobs", "lamah:10:prec",
           "lamah:10:2m_temp", "lamah:10:swe"]
    database.prepare_measurements(ids, "gail", target="1", run_id="snapshot")
    return ids

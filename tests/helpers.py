"""Local catalogue and source-table fixtures; never call measurement APIs."""


def station(sid="1"):
    return dict(id=sid, name=f"Station {sid}", watercourse="Tributary",
                lon=13.0, lat=46.6, closed=False, metadata={})


def weather_station(sid=1, **overrides):
    return dict(
        id=f"geosphere:{sid}", name=f"Weather {sid}", kind="weather", provider="geosphere",
        watercourse="", lon=13.0, lat=46.6, closed=False,
        metadata=dict(dict(id=sid, name=f"Weather {sid}", type="INDIVIDUAL", group_id=None,
                           altitude=1000, is_active=True, lon=13.0, lat=46.6), **overrides),
    )


def series(sid="1"):
    return dict(id=f"{sid}:discharge:hourly", station_id=sid, parameter="discharge", unit="m³/s")


def seed_series(database, station_id, measurements):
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
    from flowmorrow.app import preparation, training, evaluation

    app = create_app(database, discovery_manager)
    tabs = find(app.layout, "model-tabs").children
    for tab, module in zip(tabs, (preparation, training, evaluation)):
        tab.children = [module.layout()]
        module.register_callbacks(app, database)
    return app


def fixture_drainage(test):
    """Synthetic test-only topology; production has no application-curated links."""
    from unittest.mock import patch

    context = patch.dict("flowmorrow.drainage.DRAINAGE", {
        "gail": {"212613": "212647", "212647": "212670", "212670": "212753",
                 "212753": "212787", "212761": "212787", "212787": None},
    }, clear=True)
    context.start()
    test.addCleanup(context.stop)

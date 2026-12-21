"""Browser UI for Flowmorrow."""

from dash import Dash, dcc, html

from flowmorrow import __version__


def create_app() -> Dash:
    """Create the local application with an empty, responsive home screen."""
    app = Dash(__name__, title="Flowmorrow", update_title=None)
    app.layout = html.Div(
        [
            html.Header(
                [
                    html.H1(
                        [
                            "Flowmorrow",
                            html.Span(
                                f"v{__version__.removesuffix('.0')}",
                                className="app-version",
                                title=f"Version {__version__}",
                            ),
                        ],
                        className="app-name",
                    ),
                    html.Div(
                        [
                            dcc.Dropdown(
                                id="river-selector",
                                options=[],
                                value=None,
                                placeholder="Select a river",
                            ),
                        ],
                        className="river-selector",
                    ),
                ],
                className="app-header",
            ),
            html.Main(className="content-grid"),
        ],
        className="app-shell",
    )
    return app

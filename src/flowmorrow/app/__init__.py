"""Browser UI for Flowmorrow."""

from dash import Dash, html


def create_app() -> Dash:
    """Create the local application with an empty, responsive home screen."""
    app = Dash(__name__, title="Flowmorrow", update_title=None)
    app.layout = html.Div(
        [
            html.Header(
                html.H1("Flowmorrow", className="app-name"),
                className="app-header",
            ),
            html.Main(className="content-grid"),
        ],
        className="app-shell",
    )
    return app

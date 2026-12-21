"""Run with python -m flowmorrow.app."""

from flowmorrow.app import create_app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=8050, debug=False)

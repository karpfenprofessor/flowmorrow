"""Minimal command-line entry point for the local app."""

import argparse

from flowmorrow.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="flowmorrow")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("app", help="Start the local Dash web application.")
    parser.parse_args()
    create_app().run(host="127.0.0.1", port=8050, debug=False)

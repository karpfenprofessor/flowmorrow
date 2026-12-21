# Flowmorrow

A lightweight local Python app for short-term river discharge forecasts.
Currently, the Dash UI contains only the application header and an empty home screen.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first.
From the project root:

```powershell
uv sync --locked
uv run --locked flowmorrow app
```

Open <http://127.0.0.1:8050>. Stop the server with `Ctrl+C`.

`uv` manages the local `.venv` and installs Python 3.12 if needed. The committed
`uv.lock` records dependency versions for reproducible installations.
The module command `uv run --locked python -m flowmorrow.app` also remains available.

The UI uses Dash with plain CSS. The main area is a responsive grid: future
content containers will appear side by side when space allows and stack on
narrow screens. There are no placeholder containers or forecasting features yet.

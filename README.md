# Flowmorrow

A lightweight local Python app for short-term river discharge forecasts.
Currently, the Dash UI contains only the application header and an empty home screen.

## Run locally

Requires Python 3.12 or newer. From the project root on Windows:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m flowmorrow.app
```

Open <http://127.0.0.1:8050>. Stop the server with `Ctrl+C`.

The UI uses Dash with plain CSS. The main area is a responsive grid: future
content containers will appear side by side when space allows and stack on
narrow screens. There are no placeholder containers or forecasting features yet.

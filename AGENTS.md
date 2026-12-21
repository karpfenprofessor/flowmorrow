# Flowmorrow

Flowmorrow is intended to be a lightweight, local Python app for short-term river discharge forecasts. It will ingest precipitation and discharge measurements from multiple locations and train on historical data.

The package separates the future UI (`app`), API providers (`providers`), local storage (`storage`), and forecasting (`forecasting`). For storage, the Kalix project is a reference: archive raw responses locally and store normalized time series in DuckDB.

APIs, stations, forecast horizons, models, and UI details will be chosen later. The directory layout is only a starting point.

## Development tests

Use offline tests and mocked API responses during normal development. Do not
enable `FLOWMORROW_LIVE_TESTS` or run live API integration tests unless the user
explicitly requests a live check. Live integration tests remain opt-in and are
skipped by default.

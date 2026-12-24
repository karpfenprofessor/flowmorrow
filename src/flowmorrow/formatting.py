"""Small labels for locally stored hourly measurements."""


def measurement_label(series):
    parameter = series.get("parameter")
    title = (parameter.replace("_", " ").capitalize() if parameter
             else series.get("series_id") or series["id"])
    details = series.get("unit")
    return f"{title} ({details})" if details else title

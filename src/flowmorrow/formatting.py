"""Small text labels shared by discovery and sync logs."""


def measurement_label(series):
    parameter = series.get("parameter")
    title = (parameter.replace("_", " ").capitalize() if parameter
             else series.get("series_id") or series["id"])
    details = ", ".join(str(value) for value in (series.get("frequency"), series.get("unit"))
                        if value)
    return f"{title} ({details})" if details else title

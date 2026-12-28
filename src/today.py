"""One-off: own-station hourly rain per NZ day, as the rain card will see it."""
import pandas as pd
from . import ecowitt
o = ecowitt.hourly({"id": "ICROMW99"}, pd.Timestamp("2026-12-24 22:00", tz="UTC"))
o["nz"] = o["time_utc"].dt.tz_convert("Pacific/Auckland")
o["day"] = (o["nz"] - pd.Timedelta(minutes=1)).dt.strftime("%Y-%m-%d")
print(o.groupby("day")["precip"].agg(["sum", "count"]).round(2).to_string())
w = o[o.precip > 0][["nz", "precip"]]
print(w.tail(15).to_string())

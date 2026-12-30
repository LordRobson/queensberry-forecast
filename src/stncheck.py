"""One-off: daily rain per station from the cache, and the biggest hours."""
import pandas as pd
from . import config as C, store
from .run import OBS_LOG, ingest_obs
pd.set_option("display.width", 200)
ingest_obs()
raw = store.read(OBS_LOG, ["time_utc"]); raw = raw[raw["station"].isin(C.STATIONS)]
raw = raw[raw.time_utc > "2026-12-24 22:00"].copy()
raw["day"] = (raw.time_utc.dt.tz_convert("Pacific/Auckland") - pd.Timedelta(minutes=1)).dt.strftime("%m-%d")
print(raw.pivot_table(index="day", columns="station", values="precip", aggfunc="sum").round(1).to_string())
x = raw[raw.day == "12-28"].pivot_table(index="time_utc", columns="station", values="precip")
x.index = x.index.tz_convert("Pacific/Auckland").strftime("%H:%M")
print(x.loc["08:00":"20:00"].round(2).to_string())

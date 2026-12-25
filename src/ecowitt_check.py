"""One-off: what hourly rows does the pipeline get for the owner's station?"""
import os, requests, pandas as pd
from . import config as C, wu
key, st = os.environ["WU_API_KEY"], C.LIVE_STATION["id"]
for d in ("20261224", "20261225"):
    for label, dec in (("plain", False), ("decimal", True)):
        js = wu.fetch_day(st, pd.Timestamp(d).date(), key, decimal=dec)
        o = js.get("observations") or []
        print(d, label, "n =", len(o), [(x["obsTimeUtc"][5:16], (x.get("metric") or {}).get("tempAvg")) for x in o][-6:])
df = wu.recent(st, key, days=2, fill_plain=True)
print(df[df["time_utc"] >= pd.Timestamp("2026-12-24T20:00:00Z")].to_string())

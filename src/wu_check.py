"""One-off: what does Weather Underground hold for the owner's own station? Prints counts and times, never the key."""
import os
import requests
from . import config as C

key, st = os.environ["WU_API_KEY"], C.LIVE_STATION["id"]
base = "https://api.weather.com/v2/pws"
def get(path, **p):
    r = requests.get(f"{base}/{path}", params={"stationId": st, "format": "json", "units": "m", "apiKey": key, **p}, timeout=30)
    return r.status_code, (r.json() if r.status_code == 200 and r.text.strip() else {})
code, js = get("observations/current")
obs = js.get("observations") or []
print("current:", code, "n =", len(obs), [(o.get("obsTimeUtc"), (o.get("metric") or {}).get("temp"), o.get("humidity")) for o in obs])
for d in ("20261224", "20261225"):
    code, js = get("history/hourly", date=d)
    o = js.get("observations") or []
    print("hourly", d, code, "n =", len(o), [(x["obsTimeUtc"][11:16], (x.get("metric") or {}).get("tempAvg")) for x in o][-8:])
code, js = get("history/all", date="20261225")
o = js.get("observations") or []
print("all-obs 20261225", code, "n =", len(o), [(x["obsTimeUtc"][11:16], (x.get("metric") or {}).get("tempAvg")) for x in o][-5:])

print("---- production path ----")
from . import wu
import pandas as pd
raw = wu.fetch_day(st, wu.datetime.now(wu.ZoneInfo(C.TZ)).date(), key)
print("fetch_day today:", len(raw.get("observations") or []), "raw obs; first keys:", sorted((raw.get("observations") or [{}])[0].keys())[:12])
for o in (raw.get("observations") or [])[-3:]:
    print(" ", o.get("obsTimeUtc"), (o.get("metric") or {}).get("tempAvg"), o.get("humidityAvg"))
df = wu.recent(st, key, days=2)
print("recent():", len(df), "rows;", df["time_utc"].min() if len(df) else None, "->", df["time_utc"].max() if len(df) else None)
print(df.tail(4).to_string())

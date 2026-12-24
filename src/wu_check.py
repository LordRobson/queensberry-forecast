"""One-off: compare WU hourly-history calls for the owner's own station. Prints counts and times, never the key."""
import os
import requests
from . import config as C

key, st = os.environ["WU_API_KEY"], C.LIVE_STATION["id"]
url = "https://api.weather.com/v2/pws/history/hourly"
for label, extra in [("plain", {}), ("decimal", {"numericPrecision": "decimal"})]:
    for d in ("20261225",):
        r = requests.get(url, params={"stationId": st, "format": "json", "units": "m", "date": d, "apiKey": key, **extra}, timeout=30)
        o = (r.json() if r.status_code == 200 and r.text.strip() else {}).get("observations") or []
        print(label, d, r.status_code, "n =", len(o), [(x["obsTimeUtc"][11:16], (x.get("metric") or {}).get("tempAvg"), x.get("humidityAvg")) for x in o][-6:])

"""One-off: which WU endpoints are current for the three neighbour stations?"""
import os, requests
key = os.environ["WU_API_KEY"]
B = "https://api.weather.com/v2/pws/"
def go(label, path, st, **p):
    try:
        r = requests.get(B + path, params={"stationId": st, "format": "json", "units": "m", "apiKey": key, **p}, timeout=30)
        o = (r.json() if r.status_code == 200 and r.text.strip() else {}).get("observations") or []
        print("PROBE", st, label, "http", r.status_code, "n", len(o), "newest", max([x.get("obsTimeUtc", "") for x in o], default=None), "oldest", min([x.get("obsTimeUtc", "") for x in o], default=None),
              "temp_last", (o[-1].get("metric") or {}).get("temp") if o and "temp" in (o[-1].get("metric") or {}) else (o[-1].get("metric") or {}).get("tempAvg") if o else None)
    except Exception as e:
        print("PROBE", st, label, "error", e)
for st in ("ICROMW58", "ICROMW76"):
    go("history/hourly today PLAIN", "history/hourly", st, date="20261226")
    go("history/hourly today DECIMAL", "history/hourly", st, date="20261226", numericPrecision="decimal")
    go("history/hourly yesterday DECIMAL", "history/hourly", st, date="20261225", numericPrecision="decimal")
    go("history/hourly yesterday PLAIN", "history/hourly", st, date="20261225")

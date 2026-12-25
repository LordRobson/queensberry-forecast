"""One-off: shape of Ecowitt history for the owner's station."""
import requests, pandas as pd
from . import ecowitt
app, api, mac = ecowitt.creds()
end = pd.Timestamp.now(tz="UTC"); start = end - pd.Timedelta(hours=20)
nz = lambda t: t.tz_convert("Pacific/Auckland").strftime("%Y-%m-%d %H:%M:%S")
for cyc in ("30min",):
    r = requests.get("https://api.ecowitt.net/api/v3/device/history", params={"application_key": app, "api_key": api, "mac": mac,
        "start_date": nz(start), "end_date": nz(end), "cycle_type": cyc, "call_back": "outdoor,wind,rainfall,solar_and_uvi", **ecowitt.UNITS}, timeout=60)
    js = r.json() if r.text.strip() else {}
    print(cyc, "http", r.status_code, "code", js.get("code"), "msg", js.get("msg"))
    def walk(d, pre=""):
        for k, v in (d or {}).items():
            if isinstance(v, dict) and "list" in v:
                L = v["list"]; ks = list(L)[:2] + list(L)[-2:] if isinstance(L, dict) else []
                print("  ", pre + k, v.get("unit"), "n =", len(L), [(kk, L[kk]) for kk in ks] if isinstance(L, dict) else L[:2])
            elif isinstance(v, dict):
                walk(v, pre + k + ".")
    walk(js.get("data"))
    import json
    print("   RAW:", json.dumps(js.get("data"))[:700])

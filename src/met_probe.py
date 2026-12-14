"""One-off probe of the MetService Weather Stations API (beta), run from GitHub Actions.

Prints only the response SHAPE (field names, types, units, counts, freshness), not the observation values, because the
Actions logs of a public repo are public and MetService's terms don't allow republishing their data.
"""
import json
import os
import sys

import requests

BASE = "https://test.api.observations.metservice.com/weather-stations/v2"
STATION = os.environ.get("MET_STATION", "NZTHE")


def shape(x, depth=0):
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in x.items()} if depth < 4 else "{...}"
    if isinstance(x, list):
        return [shape(x[0], depth + 1), f"... {len(x)} items"] if x else []
    return type(x).__name__ if x is not None else "null"


def get(path, **params):
    r = requests.get(BASE + path, params=params, timeout=(10, 30),
                     headers={"Authorization": f"Bearer {os.environ['MET_API_KEY']}"})
    print(f"GET {path} {params or ''} -> HTTP {r.status_code}")
    try:
        body = r.json()
        if r.status_code >= 400:   # error bodies carry no observation data: show them in full
            print("error body:", json.dumps(body)[:800])
        return r.status_code, body
    except ValueError:
        print("non-JSON body, first 200 chars:", r.text[:200])
        return r.status_code, None


def main():
    if not os.environ.get("MET_API_KEY"):
        sys.exit("MET_API_KEY secret is not set (repo Settings > Secrets and variables > Actions).")
    code, j = get(f"/stations/{STATION}/observations/latest")
    if j is not None:
        print("latest shape:", json.dumps(shape(j), indent=1)[:3500])
        md = j.get("metadata", {}) if isinstance(j, dict) else {}
        print("units:", json.dumps(md.get("units"))[:1500])
        print("generated_at:", md.get("generated_at"))
    code, j = get(f"/stations/{STATION}/observations", last_minutes=180)
    if j is not None:
        u = j["metadata"]["units"]
        print("WIND/RAIN/TEMP UNITS:", {k: v for k, v in u.items() if k.startswith(("wind_speed_1min", "wind_gust_speed_1min", "wind_from_direction_1min", "rainfall_1min", "rainfall_1h", "air_temperature_1min", "relative_humidity_1min"))})
        rows = j["observations"]
        print("ROW KEYS NOT ENDING IN A MEASURE SUFFIX:", [k for k in rows[0] if "min" not in k and "1h" not in k and "10" not in k][:30])
        print("TIME-LIKE KEYS:", [k for k in rows[0] if "time" in k.lower()], "| first/last time field types:", [type(rows[i].get("observation_time")).__name__ for i in (0, -1)])
        print("ROW ORDER:", [rows[i].get("observation_time", "")[:0] or "see below" for i in (0,)], "newest-first check:", rows[0].get("observation_time", "") > rows[-1].get("observation_time", ""))
        print("NULL RATE of 1-min temp/wind/gust/rain:", {k: sum(r.get(k) is None for r in rows) for k in ("air_temperature_1min_mean", "wind_speed_1min_mean", "wind_gust_speed_1min_max", "rainfall_1min_sum")})
        print("history shape:", json.dumps(shape(j), indent=1)[:3500])
        for k, v in (j.items() if isinstance(j, dict) else []):
            if isinstance(v, list):
                print(f"history list '{k}': {len(v)} rows (1-minute data expected ~180)")
    for cand in os.environ.get("MET_CANDIDATES", "NZWFA,NZWFX,NZWKA,NZWNK").split(","):   # guessed Wanaka IDs: status only
        get(f"/stations/{cand}/observations/latest")
    code, j = get("/stations")
    if j is not None:
        print("station list shape:", json.dumps(shape(j), indent=1)[:2500])
        rows = j.get("stations", []) if isinstance(j, dict) else j
        print(f"{len(rows)} stations in catalogue (id | name | other scalar fields):")
        for st in rows:   # catalogue entries only (names, ids, locations), never observations
            print(" | ".join(f"{k}={v}" for k, v in st.items() if not isinstance(v, (dict, list)))[:200])


if __name__ == "__main__":
    main()

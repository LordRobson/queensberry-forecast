"""One-off probe of the MetService Weather Stations API (beta), run from GitHub Actions.

Prints only the response SHAPE (field names, types, units, counts, freshness), not the observation values, because the
Actions logs of a public repo are public and MetService's terms don't allow republishing their data.
"""
import json
import os
import sys

import requests

BASE = "https://test.api.observations.metservice.com/weather-stations/v2"
STATION = os.environ.get("MET_STATION", "1000027242")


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
        return r.status_code, r.json()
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
        print("history shape:", json.dumps(shape(j), indent=1)[:3500])
        for k, v in (j.items() if isinstance(j, dict) else []):
            if isinstance(v, list):
                print(f"history list '{k}': {len(v)} rows (1-minute data expected ~180)")
    code, j = get("/stations", q="Queensberry")
    if j is not None:
        print("station search shape:", json.dumps(shape(j), indent=1)[:2000])


if __name__ == "__main__":
    main()

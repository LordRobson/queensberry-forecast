"""One-off probe of the MetService Weather Stations API (beta), run from GitHub Actions.

Prints only counts and field availability, never observation values: the Actions logs of a public repo are public and
MetService's terms don't allow republishing their data.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

BASE = "https://test.api.observations.metservice.com/weather-stations/v2"
STATIONS = os.environ.get("MET_STATIONS", "NZCLX,NZWFA").split(",")
SOLAR = ["solar_irradiance_1min_mean", "solar_irradiance_1min_sum", "solar_irradiance_10min_sum", "solar_irradiance_1h_sum"]
OTHER = ["air_temperature_1min_mean", "dew_point_temperature_1min_mean", "msl_pressure_1min_mean", "soil_temperature_10cm_1min_mean"]


def get(path, **params):
    r = requests.get(BASE + path, params=params, timeout=(10, 30), headers={"Authorization": f"Bearer {os.environ['MET_API_KEY']}"})
    print(f"GET {path} {params or ''} -> HTTP {r.status_code}")
    return r.json() if r.status_code == 200 else None


def main():
    if not os.environ.get("MET_API_KEY"):
        sys.exit("MET_API_KEY secret is not set.")
    end = datetime.now(timezone.utc).replace(microsecond=0)
    for st in STATIONS:
        js = get(f"/stations/{st}/observations", from_date_time=(end - timedelta(minutes=90)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 to_date_time=end.strftime("%Y-%m-%dT%H:%M:%SZ")) or {}
        rows = js.get("observations", [])
        wet = sum(1 for r in rows if (r.get("rainfall_1min_sum") or 0) > 0)
        print(f"{st}: {len(rows)} rows in last 90 min; minutes with any rain recorded: {wet}; any rain in the last 30 min: "
              f"{any((r.get('rainfall_1min_sum') or 0) > 0 for r in sorted(rows, key=lambda r: r['observation_time'])[-30:])}")


if __name__ == "__main__":
    main()

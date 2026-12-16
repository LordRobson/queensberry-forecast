"""MetService Weather Stations API (beta) -> hourly observations in the same shape as wu.py (OBS_COLS, metric units).

1-minute observations are aggregated to the hour: temp/dew/rh/wind/direction are means over the 60 minutes centred on
the hour (matching how wu.py rounds to the nearest hour), gust is the maximum in that window, and rain is the sum over the
hour ending on the hour (Open-Meteo's precipitation convention). Hours with fewer than 30 one-minute readings, or that
are not yet finished, are dropped. Wind arrives in knots and is converted to km/h.

Terms: MetService data must not be republished, so the observation log is kept out of git and out of the dashboard.
"""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import numpy as np
import pandas as pd
import requests

from . import config as C

BASE = "https://test.api.observations.metservice.com/weather-stations/v2"   # beta; production host is api.observations.metservice.com
KT = 1.852
MAX_ROWS = 1440
MIN_MINUTES = 30

FIELDS = {"temp": "air_temperature_1min_mean", "dew": "dew_point_temperature_1min_mean",
          "rh": "relative_humidity_1min_mean", "wind": "wind_speed_1min_mean",
          "gust": "wind_gust_speed_1min_max", "wdir": "wind_from_direction_1min_mean",
          "precip": "rainfall_1min_sum"}
OBS_COLS = ["temp", "dew", "rh", "wind", "gust", "wdir", "precip"]


class MetError(RuntimeError):
    pass


def key_from_env():
    return os.environ.get("MET_API_KEY", "").strip() or None


def _get(path, key, params, tries=4):
    last = None
    for i in range(tries):
        try:
            r = requests.get(BASE + path, params=params, timeout=(10, 30), headers={"Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                return r.json()
            last = MetError(f"HTTP {r.status_code} {r.text[:200]}")
            if r.status_code < 500 and r.status_code != 429:
                raise last                        # a client error will not fix itself
        except (requests.ConnectionError, requests.Timeout) as e:
            last = MetError(f"{type(e).__name__}")
        time.sleep(3 * 2 ** i)
    raise last


def fetch_minutes(station, key, start, end):
    """Raw 1-minute rows between two UTC timestamps (at most MAX_ROWS)."""
    js = _get(f"/stations/{station}/observations", key,
              {"from_date_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "to_date_time": end.strftime("%Y-%m-%dT%H:%M:%SZ")})
    return js.get("observations", [])


def to_hourly(rows, now=None):
    """List of API observation dicts -> hourly frame indexed by UTC hour with OBS_COLS."""
    if not rows:
        return pd.DataFrame(columns=OBS_COLS).rename_axis("time_utc")
    df = pd.DataFrame(rows)
    t = pd.to_datetime(df["observation_time"], utc=True).dt.as_unit("ns")
    d = pd.DataFrame({"t": t})
    for k, f in FIELDS.items():
        d[k] = pd.to_numeric(df[f], errors="coerce") if f in df else np.nan
    d = d.drop_duplicates("t").set_index("t").sort_index()
    d["wind"] *= KT
    d["gust"] *= KT
    last = d.index.max()
    # centred window: observation at 10:29 belongs to the 10:00 hour, 10:31 to 11:00 (same as round("h"))
    centre = d.index.round("h")
    g = d.groupby(centre)
    out = pd.DataFrame({
        "temp": g["temp"].mean(), "dew": g["dew"].mean(), "rh": g["rh"].mean(),
        "wind": g["wind"].mean(), "gust": g["gust"].max(),
        "n": g["temp"].count(),
    })
    r = np.deg2rad(d["wdir"])
    wd = pd.DataFrame({"s": np.sin(r), "c": np.cos(r)}).groupby(centre).mean()
    out["wdir"] = (np.degrees(np.arctan2(wd["s"], wd["c"])) + 360) % 360
    # rain over the hour ending on the hour: minutes (h-60, h] -> ceil to the hour
    rain = d["precip"].groupby(d.index.ceil("h")).sum(min_count=1)
    out["precip"] = rain.reindex(out.index)
    # only complete hours: need data up to the end of the centred window and enough minutes
    out = out[(out["n"] >= MIN_MINUTES) & (out.index + pd.Timedelta(minutes=29) <= last)]
    out.index.name = "time_utc"
    return out[OBS_COLS]


def recent(station, key, days=2, now=None):
    """Hourly obs for the last `days` days as a long frame with a station column (empty frame if nothing)."""
    now = (now or pd.Timestamp.now(tz="UTC")).floor("min")
    spans = [(now - timedelta(hours=24 * (i + 1)), now - timedelta(hours=24 * i)) for i in range(int(np.ceil(days)))]
    # a 60-day rebuild is 60 slow requests: run a few at a time (each worker still retries on its own)
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda se: fetch_minutes(station, key, *se), spans))
    rows = [x for r in results for x in r]
    h = to_hourly(rows)
    if len(h) == 0:
        return pd.DataFrame(columns=["time_utc", "station"] + OBS_COLS)
    h.insert(0, "station", station)
    return h.reset_index()

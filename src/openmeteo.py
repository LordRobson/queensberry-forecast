"""Open-Meteo client (free, no key for non-commercial use) plus multi-model blending."""
import time

import numpy as np
import pandas as pd
import requests

from . import config as C
from .store import utc

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HISTORY_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
MODEL_VARS = ["temp", "dew", "cloud", "wind", "wdir", "gust", "precip"]


def _get(url, params, tries=5):
    """GET with retries. GitHub's runners sometimes fail to reach Open-Meteo for a minute (connect / TLS timeouts),
    so use a short connect timeout and back off 3, 6, 12, 24 s between attempts."""
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, timeout=(10, 30))
            if r.status_code == 200:
                return r.json()
            last = RuntimeError(f"Open-Meteo {r.status_code}: {r.text[:200]}")
            if r.status_code in (400, 404):
                break
        except requests.RequestException as e:
            last = e
        if i < tries - 1:
            time.sleep(3 * 2 ** i)
    raise last


def _base_params():
    return {
        "latitude": C.LOCATION["lat"],
        "longitude": C.LOCATION["lon"],
        "elevation": C.LOCATION["elev"],
        "hourly": ",".join(C.VARS.values()),
        "models": ",".join(C.MODELS.values()),
        "timezone": "UTC",
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
    }


def parse(js):
    """Open-Meteo JSON -> frame indexed by valid time (UTC), columns like 'temp|ecmwf'."""
    h = js["hourly"]
    idx = utc(h["time"])
    inv = {v: k for k, v in C.VARS.items()}
    cols = {}
    for key, vals in h.items():
        if key == "time":
            continue
        for alias, model_id in C.MODELS.items():
            suffix = "_" + model_id
            if key.endswith(suffix) and key[: -len(suffix)] in inv:
                cols[f"{inv[key[:-len(suffix)]]}|{alias}"] = pd.Series(vals, index=idx, dtype="float64")
    if not cols:
        raise RuntimeError("Open-Meteo response held none of the requested model columns")
    df = pd.DataFrame(cols)
    df.index.name = "valid_time"
    return df


def fetch_forecast():
    p = _base_params()
    p["forecast_days"] = C.FETCH_DAYS
    return parse(_get(FORECAST_URL, p))


def fetch_history(start, end):
    """Archived model forecasts (roughly lead 0-24h) used to train corrections from day one."""
    p = _base_params()
    p["start_date"] = pd.Timestamp(start).strftime("%Y-%m-%d")
    p["end_date"] = pd.Timestamp(end).strftime("%Y-%m-%d")
    return parse(_get(HISTORY_URL, p))


def _cols(df, var):
    return [c for c in df.columns if c.startswith(var + "|")]


def circ_mean(deg_df):
    rad = np.deg2rad(deg_df.astype(float))
    u = np.sin(rad).mean(axis=1)
    v = np.cos(rad).mean(axis=1)
    out = (np.degrees(np.arctan2(u, v)) + 360) % 360
    return out.where(deg_df.notna().any(axis=1))


def blend(df):
    """Equal-weight blend of the models, plus spread and a 'share of models that say wet'."""
    out = pd.DataFrame(index=df.index)
    for v in ["temp", "dew", "cloud", "wind", "gust", "precip"]:
        c = _cols(df, v)
        out[v] = df[c].mean(axis=1) if c else np.nan
    for v in ["temp", "wind"]:
        c = _cols(df, v)
        out[v + "_sd"] = df[c].std(axis=1, ddof=0) if c else np.nan
    c = _cols(df, "wdir")
    out["wdir"] = circ_mean(df[c]) if c else np.nan
    pc = _cols(df, "precip")
    if pc:
        known = df[pc].notna().sum(axis=1).replace(0, np.nan)
        out["p_rain_raw"] = (df[pc] >= C.WET_MM).sum(axis=1) / known
    else:
        out["p_rain_raw"] = np.nan
    return out

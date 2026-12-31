"""Open-Meteo client (free, no key for non-commercial use) plus multi-model blending."""
import time

import os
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
            if r.status_code in (400, 404) or (r.status_code == 429 and "Daily" in r.text):
                break           # a daily limit will not clear in seconds, so do not sit through the retries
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


def fetch_history_cached(start, end, path, overlap_days=3):
    """Same as fetch_history, but keeps the archive in `path` and only asks Open-Meteo for the newest days.
    Cuts the request load a lot and means a refused or failed call still leaves the last good history to train on.
    Raises only when the call fails and there is nothing cached that reaches back to `start`."""
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    old = None
    try:
        if os.path.exists(path):
            old = pd.read_csv(path, index_col=0, parse_dates=True)
            old.index = utc(old.index)
            old.index.name = "valid_time"
    except Exception:
        old = None
    covered = old is not None and len(old) and old.index.min() <= start + pd.Timedelta(days=1)
    try:
        t0 = max(start, old.index.max().floor("D") - pd.Timedelta(days=overlap_days)) if covered else start
        new = fetch_history(t0, end)
        df = new.combine_first(old) if covered else new
    except Exception:
        if covered:
            return old[old.index >= start]
        raise
    df = df[df.index >= start - pd.Timedelta(days=1)].sort_index()
    try:
        df.to_csv(path, float_format="%.3f")
    except Exception:
        pass
    return df


def _cols(df, var):
    return [c for c in df.columns if c.startswith(var + "|")]


def circ_mean(deg_df, w=None):
    rad = np.deg2rad(deg_df.astype(float))
    if w is None:
        u = np.sin(rad).mean(axis=1); v = np.cos(rad).mean(axis=1)
    else:
        wt = pd.Series(w).reindex([c for c in deg_df.columns]).to_numpy(dtype=float)
        m = deg_df.notna().to_numpy() * wt
        den = m.sum(axis=1)
        u = pd.Series((np.sin(rad).fillna(0).to_numpy() * m).sum(axis=1) / np.where(den == 0, np.nan, den), index=deg_df.index)
        v = pd.Series((np.cos(rad).fillna(0).to_numpy() * m).sum(axis=1) / np.where(den == 0, np.nan, den), index=deg_df.index)
    out = (np.degrees(np.arctan2(u, v)) + 360) % 360
    return out.where(deg_df.notna().any(axis=1))


def _wmean(df, cols, w):
    """Weighted mean across model columns, ignoring models with no value at that hour."""
    wt = np.array([w[c.split("|", 1)[1]] for c in cols], dtype=float)
    vals = df[cols].to_numpy(dtype=float)
    m = ~np.isnan(vals) * wt
    den = m.sum(axis=1)
    return pd.Series(np.where(den > 0, np.nansum(vals * m, axis=1) / np.where(den == 0, 1, den), np.nan), index=df.index)


def blend(df, weights=None):
    """Blend of the models, plus spread and a 'share of models that say wet'.
    weights: {variable: {model: weight}} from model_weights(); None means equal weights (the plain baseline)."""
    out = pd.DataFrame(index=df.index)
    def w_for(v):
        return (weights or {}).get(v)
    for v in ["temp", "dew", "cloud", "wind", "gust", "precip"]:
        c = _cols(df, v)
        w = w_for(v)
        out[v] = (df[c].mean(axis=1) if w is None else _wmean(df, c, w)) if c else np.nan
    for v in ["temp", "wind"]:
        c = _cols(df, v)
        out[v + "_sd"] = df[c].std(axis=1, ddof=0) if c else np.nan
    c = _cols(df, "wdir")
    w = w_for("wdir")
    out["wdir"] = (circ_mean(df[c]) if w is None else circ_mean(df[c], {x: w[x.split("|", 1)[1]] for x in c})) if c else np.nan
    pc = _cols(df, "precip")
    if pc:
        known = df[pc].notna().sum(axis=1).replace(0, np.nan)
        wet = (df[pc] >= C.WET_MM).astype(float).where(df[pc].notna())
        w = w_for("precip")
        out["p_rain_raw"] = (wet.sum(axis=1) / known) if w is None else _wmean(wet.rename(columns=lambda x: x), pc, w)
    else:
        out["p_rain_raw"] = np.nan
    return out


MIN_WEIGHT = 0.10      # no model is ever switched off completely
WEIGHT_DAYS = 30       # recent skill window


def model_weights(hist_raw, obs, end, days=WEIGHT_DAYS, min_hours=72):
    """Weight each model by its recent accuracy against the stations (inverse squared error, with a floor).
    obs: hourly station readings already shifted to the property height. Returns {variable: {model: weight}} or None."""
    if hist_raw is None or obs is None or not len(obs):
        return None
    t0 = end - pd.Timedelta(days=days)
    o = obs[(obs["time_utc"] > t0) & (obs["time_utc"] <= end)]
    if not len(o):
        return None
    truth = o.groupby("time_utc")[["temp", "wind", "gust"]].mean()
    wd = o.dropna(subset=["wdir"]).groupby("time_utc")["wdir"].apply(
        lambda d: (np.degrees(np.arctan2(np.sin(np.deg2rad(d)).mean(), np.cos(np.deg2rad(d)).mean())) + 360) % 360)
    truth["wdir"] = wd
    out = {}
    for v in ["temp", "wind", "gust", "wdir"]:
        errs = {}
        for c in _cols(hist_raw, v):
            m = c.split("|", 1)[1]
            j = pd.concat([hist_raw[c], truth[v]], axis=1, keys=["f", "o"]).dropna()
            j = j[(j.index > t0) & (j.index <= end)]
            if len(j) < min_hours:
                continue
            d = (j["f"] - j["o"]).abs()
            if v == "wdir":
                d = d.where(d <= 180, 360 - d)
            errs[m] = float(d.mean())
        if len(errs) < 2:
            continue
        inv = pd.Series({m: 1.0 / max(e, 0.05) ** 2 for m, e in errs.items()})
        w = inv / inv.sum()
        for _ in range(3):                      # apply the floor, then renormalise
            w = w.clip(lower=MIN_WEIGHT); w = w / w.sum()
        out[v] = {m: round(float(x), 3) for m, x in w.items()}
    if "temp" in out:
        out["dew"] = out["temp"]
    return out or None

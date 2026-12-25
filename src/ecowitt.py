"""Ecowitt.net cloud API: the owner's own station, newest reading (about every 5 minutes) including solar radiation.
Needs three repo secrets: ECOWITT_APP_KEY, ECOWITT_API_KEY, ECOWITT_MAC. Used for display only (and later cloud correction)."""
import os
import numpy as np
import pandas as pd
import requests

URL = "https://api.ecowitt.net/api/v3/device/real_time"
# unit ids: 1 = degrees C, 3 = hPa, 7 = km/h, 12 = mm, 16 = W/m2
UNITS = {"temp_unitid": 1, "pressure_unitid": 3, "wind_speed_unitid": 7, "rainfall_unitid": 12, "solar_irradiance_unitid": 16}


def creds():
    c = (os.environ.get("ECOWITT_APP_KEY"), os.environ.get("ECOWITT_API_KEY"), os.environ.get("ECOWITT_MAC"))
    return c if all(c) else None


def _num(node):
    """Ecowitt wraps every reading as {"time": "...", "unit": "...", "value": "12.3"}."""
    v = node.get("value") if isinstance(node, dict) else node
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _get(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def parse_real_time(js):
    """Pull the fields the dashboard uses out of a real_time response. None if the response is not a good reading."""
    if not isinstance(js, dict) or js.get("code") not in (0, "0") or not isinstance(js.get("data"), dict):
        return None
    d = js["data"]
    temp = _get(d, "outdoor", "temperature")
    t = None
    for node in (temp, _get(d, "wind", "wind_speed")):
        if isinstance(node, dict) and str(node.get("time", "")).isdigit():
            t = pd.Timestamp(int(node["time"]), unit="s", tz="UTC")
            break
    if t is None and str(js.get("time", "")).isdigit():
        t = pd.Timestamp(int(js["time"]), unit="s", tz="UTC")
    out = {"t": t, "temp": _num(temp), "rh": _num(_get(d, "outdoor", "humidity")),
           "wind": _num(_get(d, "wind", "wind_speed")), "gust": _num(_get(d, "wind", "wind_gust")),
           "wdir": _num(_get(d, "wind", "wind_direction")), "solar": _num(_get(d, "solar_and_uvi", "solar")),
           "uvi": _num(_get(d, "solar_and_uvi", "uvi")), "precip": _num(_get(d, "rainfall", "daily")),
           "rain_rate": _num(_get(d, "rainfall", "rain_rate"))}
    return out if t is not None and out["temp"] is not None else None


def fetch_current():
    c = creds()
    if not c:
        return None
    app, api, mac = c
    try:
        r = requests.get(URL, params={"application_key": app, "api_key": api, "mac": mac, "call_back": "all", **UNITS}, timeout=30)
        return parse_real_time(r.json()) if r.status_code == 200 else None
    except Exception:
        return None


HIST_URL = "https://api.ecowitt.net/api/v3/device/history"
HOURLY_COLS = ["time_utc", "station", "temp", "dew", "rh", "wind", "gust", "wdir", "precip", "solar"]


def _series(data, *path):
    node = _get(data, *path) or {}
    lst = node.get("list") if isinstance(node, dict) else None
    if not isinstance(lst, dict):
        return pd.Series(dtype="float64")
    s = pd.Series({pd.Timestamp(int(k), unit="s", tz="UTC"): v for k, v in lst.items() if str(k).isdigit()})
    return pd.to_numeric(s, errors="coerce").sort_index()    # "-" (no reading) becomes NaN


def parse_history(js, station):
    """30-minute Ecowitt history -> the same hourly table the WU adapter makes. Hours are labelled by their end, like WU's,
    and only complete hours (both half-hour points present) are kept."""
    if not isinstance(js, dict) or js.get("code") not in (0, "0") or not isinstance(js.get("data"), dict):
        return pd.DataFrame(columns=HOURLY_COLS)
    d = js["data"]
    cols = {"temp": _series(d, "outdoor", "temperature"), "dew": _series(d, "outdoor", "dew_point"), "rh": _series(d, "outdoor", "humidity"),
            "wind": _series(d, "wind", "wind_speed"), "gust": _series(d, "wind", "wind_gust"), "wdir": _series(d, "wind", "wind_direction"),
            "solar": _series(d, "solar_and_uvi", "solar")}
    daily = _series(d, "rainfall", "daily")
    df = pd.DataFrame(cols)
    if not len(df) or df["temp"].notna().sum() == 0:
        return pd.DataFrame(columns=HOURLY_COLS)
    step = daily.diff()
    step[step < 0] = daily[step < 0]           # the daily total resets at midnight
    df["rain"] = step.reindex(df.index).fillna(0.0).clip(lower=0)
    df["hour"] = df.index.ceil("h")             # point at 10:30 and 11:00 both belong to the hour ending 11:00
    rows = []
    for h, g in df.groupby("hour"):
        g = g.dropna(subset=["temp"])
        if len(g) < 2:                          # incomplete hour (still in progress, or a gap)
            continue
        w = g["wdir"].dropna()
        wd = None
        if len(w):
            wd = float((np.degrees(np.arctan2(np.sin(np.deg2rad(w)).mean(), np.cos(np.deg2rad(w)).mean())) + 360) % 360)
        rows.append({"time_utc": h, "station": station, "temp": g["temp"].mean(), "dew": g["dew"].mean(), "rh": g["rh"].mean(),
                     "wind": g["wind"].mean(), "gust": g["gust"].max(), "wdir": wd, "precip": g["rain"].sum(), "solar": g["solar"].mean()})
    return pd.DataFrame(rows, columns=HOURLY_COLS)


def hourly(station, start, end=None):
    """Hourly observations from `start` (UTC timestamp) to now, or an empty table if the credentials or the call fail."""
    c = creds()
    if not c:
        return pd.DataFrame(columns=HOURLY_COLS)
    app, api, mac = c
    end = end or pd.Timestamp.now(tz="UTC")
    nz = lambda t: t.tz_convert("Pacific/Auckland").strftime("%Y-%m-%d %H:%M:%S")
    try:
        r = requests.get(HIST_URL, params={"application_key": app, "api_key": api, "mac": mac, "start_date": nz(start), "end_date": nz(end),
                                           "cycle_type": "30min", "call_back": "outdoor,wind,rainfall,solar_and_uvi", **UNITS}, timeout=60)
        return parse_history(r.json(), station) if r.status_code == 200 else pd.DataFrame(columns=HOURLY_COLS)
    except Exception:
        return pd.DataFrame(columns=HOURLY_COLS)

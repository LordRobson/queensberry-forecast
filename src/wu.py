"""Weather Underground PWS observations (api.weather.com, hourly history, metric units).

The API needs a key (WU_API_KEY). It is free for people who own / register a station.
"""
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from . import config as C
from .store import utc

URL = "https://api.weather.com/v2/pws/history/hourly"
OBS_COLS = ["temp", "dew", "rh", "wind", "gust", "wdir", "precip"]


class WUError(RuntimeError):
    pass


def parse_hourly(js, precip_mode=None):
    """WU JSON -> frame indexed by hour (UTC) with OBS_COLS.

    Timestamps are rounded to the nearest hour, so an observation ending 08:59 labels hour 09:00.
    That matches Open-Meteo's 'preceding hour' convention for gusts and rain.
    precip_mode: 'hourly', 'cumulative' (daily running total) or None to auto-detect.
    """
    rows = []
    for o in js.get("observations", []) or []:
        m = o.get("metric") or {}
        t0 = pd.Timestamp(o["obsTimeUtc"])
        if 2 < t0.minute < 50:   # the hour in progress: not a finished hourly record, and it would overwrite the last full one
            continue
        rows.append({
            "time_utc": t0.round("h"),
            "temp": m.get("tempAvg"),
            "dew": m.get("dewptAvg"),
            "rh": o.get("humidityAvg"),
            "wind": m.get("windspeedAvg"),
            "gust": m.get("windgustHigh"),
            "wdir": o.get("winddirAvg"),
            "precip": m.get("precipTotal"),
        })
    if not rows:
        return pd.DataFrame(columns=OBS_COLS).rename_axis("time_utc")
    df = pd.DataFrame(rows)
    df["time_utc"] = utc(df["time_utc"])
    df = df.drop_duplicates("time_utc", keep="last").set_index("time_utc").sort_index()
    df = df.apply(pd.to_numeric, errors="coerce")
    df["precip"] = _fix_precip(df["precip"], precip_mode)
    return df[OBS_COLS]


def _fix_precip(s, mode=None):
    """WU's hourly records carry precipTotal as the running total for the local day (it resets at local midnight).
    Convert it to rain per hour. Set WU_PRECIP_MODE=hourly if a station ever reports per-hour amounts.
    A missing record keeps the previous total (so a gap cannot look like a reset), and a day whose first record is
    not at the start of the local day (the edge of a 7-day window) cannot tell what fell earlier, so that hour is 0."""
    mode = mode or os.environ.get("WU_PRECIP_MODE") or "cumulative"
    if mode == "hourly":
        return s.fillna(0.0)
    local = s.index.tz_convert(C.TZ)
    parts = []
    for _, g in s.groupby(local.date):
        g = g.ffill()
        d = g.diff()
        first_local = g.index[0].tz_convert(C.TZ)
        d.iloc[0] = (g.iloc[0] if first_local.hour <= 1 else 0.0)
        parts.append(d.fillna(0.0).clip(lower=0))
    return pd.concat(parts).reindex(s.index)


def fetch_day(station, day, key, decimal=True):
    params = {"stationId": station, "format": "json", "units": "m",
              "date": day.strftime("%Y%m%d"), "apiKey": key}
    if decimal:
        params["numericPrecision"] = "decimal"
    last = None
    for i in range(3):
        try:
            r = requests.get(URL, params=params, timeout=30)
        except requests.RequestException as e:
            last = e
            time.sleep(2 * (i + 1))
            continue
        if r.status_code == 429:
            last = WUError("WU rate limit (429)")
            time.sleep(20)
            continue
        if r.status_code == 204:
            return {"observations": []}
        if r.status_code in (401, 403):
            raise WUError(f"WU rejected the API key ({r.status_code}); check the WU_API_KEY secret")
        if r.status_code == 200:
            return r.json()
        last = WUError(f"WU {r.status_code}: {r.text[:200]}")
        time.sleep(2 * (i + 1))
    raise WUError(f"WU request failed for {station} {day}: {last}")


def fetch_7day(station, key, decimal=True):
    """Last 7 days of hourly records in one call. Unlike history-by-date, which sometimes returns only the first record
    of a day, this stays current and complete."""
    params = {"stationId": station, "format": "json", "units": "m", "apiKey": key}
    if decimal:
        params["numericPrecision"] = "decimal"
    last = None
    for attempt in range(3):
        try:
            r = requests.get("https://api.weather.com/v2/pws/observations/hourly/7day", params=params, timeout=30)
            if r.status_code == 200 and r.text.strip():
                return r.json()
            if r.status_code in (204, 404):
                return {}
            last = WUError(f"HTTP {r.status_code}")
        except requests.RequestException as e:
            last = e
        time.sleep(2 + 3 * attempt)
    raise WUError(f"{station}: {last}")


def recent(station, key, days=2, today=None, pause=0.3, fill_plain=False):
    """Hourly obs for the last `days` local days (today included), as a long frame with a station column."""
    today = today or datetime.now(ZoneInfo(C.TZ)).date()
    frames = []
    if days <= 7 and not os.environ.get("WU_BY_DATE"):
        f = parse_hourly(fetch_7day(station, key))
        if fill_plain or not len(f) or f["temp"].isna().any():
            f = f.combine_first(parse_hourly(fetch_7day(station, key, decimal=False)))
        frames = [f]
    for n in range(0 if frames else days):
        day = today - timedelta(days=n)
        f = parse_hourly(fetch_day(station, day, key))
        if fill_plain or not len(f) or f["temp"].isna().any():
            # A brand-new station can return nothing from the decimal-precision call for a while; the plain call has the
            # same readings rounded to whole numbers. Use it only to fill what the decimal call lacks.
            f = f.combine_first(parse_hourly(fetch_day(station, day, key, decimal=False)))
            time.sleep(pause)
        frames.append(f)
        time.sleep(pause)
    df = pd.concat([f for f in frames if len(f)]) if any(len(f) for f in frames) else pd.DataFrame(columns=OBS_COLS)
    if len(df) == 0:
        return pd.DataFrame(columns=["time_utc", "station"] + OBS_COLS)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df.insert(0, "station", station)
    return df.reset_index()


def fetch_current(station, key):
    """Latest instantaneous reading (about every 5 minutes), or None. Rain is today's running total."""
    try:
        r = requests.get("https://api.weather.com/v2/pws/observations/current",
                         params={"stationId": station, "format": "json", "units": "m", "numericPrecision": "decimal", "apiKey": key}, timeout=30)
        if r.status_code != 200 or not r.text.strip():
            return None
        o = (r.json().get("observations") or [None])[0]
        if not o:
            return None
        m = o.get("metric") or {}
        return {"t": pd.Timestamp(o["obsTimeUtc"]), "temp": m.get("temp"), "rh": o.get("humidity"), "wind": m.get("windSpeed"),
                "gust": m.get("windGust"), "wdir": o.get("winddir"), "precip": m.get("precipTotal")}
    except Exception:
        return None


def key_from_env():
    return os.environ.get("WU_API_KEY", "").strip() or None

"""Ecowitt.net cloud API: the owner's own station, newest reading (about every 5 minutes) including solar radiation.
Needs three repo secrets: ECOWITT_APP_KEY, ECOWITT_API_KEY, ECOWITT_MAC. Used for display only (and later cloud correction)."""
import os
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

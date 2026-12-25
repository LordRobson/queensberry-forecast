"""Central configuration for the Queensberry micro-forecast pipeline."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"      # append-only CSV logs, committed to git
SITE = ROOT / "site"      # built dashboard, deployed to GitHub Pages, never committed
STATIC = ROOT / "docs"    # dashboard source (index.html)

TZ = "Pacific/Auckland"

# Forecast point, deliberately rounded to ~1 km: the repo and dashboard are public, and Open-Meteo's ~10 km grid gains nothing from more precision.
# Elevation (metres) is the real property elevation, which Open-Meteo uses to adjust temperature.
LOCATION = {"name": "Queensberry, Wanaka", "lat": -44.80, "lon": 169.31, "elev": 500}

# Observation stations used as ground truth. Each gets its own bias correction; the Queensberry forecast is the
# weighted mean of them. OBS_SOURCE picks the adapter: "metservice" (MetService Weather Stations API, key MET_API_KEY)
# or "wu" (Weather Underground, key WU_API_KEY).
OBS_SOURCE = "wu"
STATIONS = {
    # elev = station height in metres. Temperature and dew point are shifted to the property height (LAPSE) before
    # fitting, so a lower station does not drag the Queensberry forecast warm. weight = share of the final forecast.
    "ICROMW58": {"weight": 1.0, "elev": 480},
    "ICROMW66": {"weight": 1.0, "elev": 462},
    "ICROMW76": {"weight": 0.5, "elev": 341},
    # Own station (WS3900 + WS69, 500 m). Readings count only from 'since' (install and calibration finished 11:00 NZ, 25 Dec).
    # It has zero weight until it has MIN_OBS_HOURS of matched readings, then it becomes the strongest voice.
    "ICROMW99": {"weight": 2.0, "elev": 500, "own": True, "since": "2026-12-24T22:00:00Z", "source": "ecowitt"},
}
# Own station, shown in "Right now" only (readings are not used for corrections until it is added to STATIONS above).
LIVE_STATION = {"id": "ICROMW99", "elev": 500}
LAPSE = 6.5 / 1000   # degrees C per metre, same rate Open-Meteo uses for its elevation downscaling
# While False, observations are logged and scored but never used to adjust the forecast.
# On from 2026-12-17 using Cluden Hill only (closest match in altitude); Wanaka AWS (NZWFA, 348 m, lakeside) was left out.
APPLY_CORRECTIONS = True

# Free global models on Open-Meteo: short name -> Open-Meteo model id
MODELS = {"ecmwf": "ecmwf_ifs025", "icon": "icon_global", "gfs": "gfs_global"}

# Short variable name -> Open-Meteo hourly variable
VARS = {
    "temp": "temperature_2m",
    "dew": "dew_point_2m",
    "cloud": "cloud_cover",
    "wind": "wind_speed_10m",
    "wdir": "wind_direction_10m",
    "gust": "wind_gusts_10m",
    "precip": "precipitation",
}

FORECAST_HOURS = 48      # how far ahead we forecast and score
FETCH_DAYS = 3           # days requested from Open-Meteo (covers 48h from any hour)
TRAIN_DAYS = 60          # rolling window used to fit corrections
WET_MM = 0.2             # an hour with >= this much rain counts as wet
LOG_SLOT_HOURS = 6       # one forecast snapshot is logged per slot (4 a day)
MIN_OBS_HOURS = 72       # below this many matched hours a correction stays at identity

# Nor'wester (foehn) flag: wind from this compass range (degrees, direction it blows FROM) and at least this strong.
FOEHN = {"dir_min": 275, "dir_max": 350, "wind_likely": 25, "gust_likely": 45, "wind_possible": 18, "gust_possible": 35}

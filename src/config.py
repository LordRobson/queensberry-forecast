"""Central configuration for the Queensberry micro-forecast pipeline."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"      # append-only CSV logs, committed to git
SITE = ROOT / "site"      # built dashboard, deployed to GitHub Pages, never committed
STATIC = ROOT / "docs"    # dashboard source (index.html)

TZ = "Pacific/Auckland"

# Forecast point. Open-Meteo's grid is roughly 9-11 km, so a few km of error here does not matter,
# but please confirm the elevation (metres) for the spot you care about.
LOCATION = {"name": "Queensberry, Wanaka", "lat": -44.90, "lon": 169.25, "elev": 500}

# Weather Underground personal weather stations used as ground truth.
# Each gets its own bias correction; the Queensberry forecast is the weighted mean of them.
STATIONS = {
    "ICROMW58": {"weight": 1.0},
    "ICROMW76": {"weight": 1.0},
}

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

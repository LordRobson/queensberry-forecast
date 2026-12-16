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
OBS_SOURCE = "metservice"
STATIONS = {
    "NZCLX": {"weight": 1.0},     # Cluden Hill (WMO 93822), 445 m, ~15 km east of the forecast point
    "NZWFA": {"weight": 1.0},     # Wanaka AWS, 348 m, ~10 km north-west of the forecast point
}
# While False, observations are logged and scored but never used to adjust the forecast. Turn on only when you are
# happy that these stations are representative of the property.
APPLY_CORRECTIONS = False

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

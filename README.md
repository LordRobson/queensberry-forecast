# Queensberry micro-forecast

A free, cloud-only 48-hour forecast for Queensberry (Wanaka), corrected against two local Weather Underground
stations (ICROMW58, ICROMW76) and scored against what actually happened. Nothing runs on your computer: GitHub
Actions does the work every hour and GitHub Pages hosts the phone dashboard.

## Setup (about 10 minutes)

1. **Create a GitHub repository** (public; free GitHub accounts can only use Pages on public repos) and upload
   this folder's contents to it. The logs and dashboard are then public. Your API key is not, it lives in a secret.
2. **Add the Weather Underground key**: repo Settings > Secrets and variables > Actions > New repository secret,
   name `WU_API_KEY`. WU keys are free if you own or register a station (account > API Keys).
3. **Turn on Pages**: Settings > Pages > Source: **GitHub Actions**.
4. **Run `smoke-test`** (Actions tab > smoke-test > Run workflow). It runs the unit tests, then calls Open-Meteo and
   WU for real and prints what came back: which models answered, how far each station is from the forecast point,
   and how WU reports rainfall. Read its output before trusting anything else. Fix any PROBLEMS it lists.
5. **Run `bootstrap-obs`** once (45 days of station history) so corrections work from the first forecast.
6. **Run `forecast`** once by hand. After that it runs hourly. Your dashboard is at
   `https://<your-username>.github.io/<repo-name>/`. On your phone, use Share > Add to Home Screen.

## What it does each hour

1. Pulls the last 2 days of hourly observations from both stations.
2. Pulls ECMWF, ICON and GFS forecasts from Open-Meteo for Queensberry and blends them.
3. Fits a local correction per station on the last 60 days (archived model forecasts vs station observations):
   - **Temperature**: ridge regression on hour of day, sun angle, cloud, wind and a clear-calm-night cooling index (frost hollows).
   - **Wind and gusts**: ratio per 45-degree wind direction, separately for day and night (valley drainage vs foehn).
   - **Wind direction**: offset per sector. **Rain**: calibrated probability from how many models say wet.
   Each piece stays at "no change" until it has at least 72 matched hours.
4. Averages the two stations (weights in `src/config.py`) into the Queensberry forecast.
5. Every 6 hours, logs the forecast it issued (`data/forecast_*_log.csv`). Later runs score those snapshots against
   observations and publish the scorecard: raw models vs blend vs corrected vs persistence, by lead time.

## Reading the scorecard honestly

- Score = error against the stations, so it measures "does it match what the stations recorded", not truth at your gate.
- The correction is trained on archived forecasts from roughly 0-24 h ahead, so check the 25-48 h columns: that is where skill is hardest.
- Overall temperature error can hide the frost story. The **clear calm night** row scores only those hours, which is
  where the correction should win. If corrected is worse than the raw blend, it isn't earning its keep.
- Summer data teaches little about frost. The 60-day window will adapt as autumn arrives.

## Known assumptions to check on your first runs

- **Forecast point**: `LOCATION` in `src/config.py` is approximate (-44.90, 169.25, 320 m). Open-Meteo's grid is ~10 km so
  small errors don't matter, but set the elevation to your spot.
- **Stations**: the smoke test prints each station's distance from the forecast point. IDs starting `ICROMW` are
  Cromwell-area; if one is far from Queensberry or sits somewhere very different (valley floor vs exposed terrace),
  that is useful micro-climate signal but changes how to read its corrections. Weights are in `STATIONS`.
- **WU rainfall**: WU can report `precipTotal` as hourly or as a daily running total. The code detects which, and you can
  force it with a `WU_PRECIP_MODE` env var (`hourly` or `cumulative`). Check the smoke test's raw values on a wet day.
- **Schedules**: GitHub may run the hourly job a few minutes late or skip one. The dashboard warns when data is over 3 hours old.

## Files

| Path | Purpose |
|---|---|
| `src/run.py` | hourly job |
| `src/openmeteo.py`, `src/wu.py` | data sources |
| `src/correct.py` | local bias correction |
| `src/verify.py` | scorecard |
| `src/smoke.py`, `src/bootstrap.py` | first-run tools |
| `docs/index.html` | dashboard (copied to the published site each run) |
| `data/` | append-only CSV logs (obs, raw forecasts, corrected forecasts) |
| `tests/` | offline tests on synthetic data: `python -m pytest -q tests` |

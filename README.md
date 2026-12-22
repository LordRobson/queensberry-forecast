# Queensberry micro-forecast

A free, cloud-only 48-hour forecast for Queensberry (Wanaka), corrected against two local Weather Underground
stations (ICROMW58, ICROMW76) and scored against what actually happened. Nothing runs on your computer: GitHub
Actions does the work every hour and GitHub Pages hosts the phone dashboard.

## Publishing rules (MetService beta terms, agreed 2026-12-22)

- The **public** page and `site/data/` show only MetService warnings, the summary accuracy table and the wind-direction factors, with MetService attribution.
- A forecast corrected with MetService data counts as our own forecast and may **not** be published, and neither may the readings. The corrected forecast, its written summary and the readings stay private (`private_site/`, `private_data/`). A derived rating such as a go/no-go for a job is allowed.
- If the beta ends and the API isn't continued, MetService asks that stored readings be deleted. Scores and corrections are ours to keep.

## Old note: raw models only (before station data)

There is no Weather Underground key, so this runs in **raw-model mode**: the forecast is the average of ECMWF, ICON
and GFS for Queensberry, with spread bands, frost flags and rain chance, but no local correction and no scorecard.
The dashboard says so in a banner. Every forecast is still logged (`data/forecast_raw_log.csv`), so once an
observation source exists, past forecasts can be scored against it.

## Setup (about 10 minutes)

1. **Create a GitHub repository** (public; free GitHub accounts can only use Pages on public repos) and upload
   this folder's contents to it. The logs and dashboard are then public.
2. **Turn on Pages**: Settings > Pages > Source: **GitHub Actions**.
3. **Run `smoke-test`** (Actions tab > smoke-test > Run workflow). It runs the unit tests, then calls Open-Meteo for
   real and prints which models answered. Read its output before trusting anything else; fix any PROBLEMS it lists.
4. **Run `forecast`** once by hand. After that it runs hourly. Your dashboard is at
   `https://<your-username>.github.io/<repo-name>/`. On your phone, use Share > Add to Home Screen.

## Turning on local corrections later

Corrections need hourly observations from a station near Queensberry. Options, none set up yet:
- **MetService 1-minute observations API**: email api.queries@metservice.com for a key, then call `GET /weatherStation`
  to find stations near Wanaka/Cromwell. Holds 60 days of history, so past logged forecasts can be scored straight away.
- **Weather Underground**: `src/wu.py` already works if you ever get a key (repo secret `WU_API_KEY`, then run
  `bootstrap-obs` once). Only for stations you own or register.
- Any other source: write an adapter that returns the same columns as `wu.recent()` (`time_utc, station, temp, dew, rh,
  wind, gust, wdir, precip`, metric units, hourly) and call it from `ingest_obs()` in `src/run.py`. The correction and
  scoring code needs no changes. Update the station names in `STATIONS` in `src/config.py` to match.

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

- **Forecast point**: `LOCATION` in `src/config.py` is approximate (-44.80, 169.31, 500 m, deliberately rounded to ~1 km because this repo is public). Open-Meteo's grid is ~10 km so
  small errors don't matter, but set the elevation to your spot.
- **Stations** (once an observation source exists): the config still lists ICROMW58 and ICROMW76 as placeholders. Replace
  them with whichever stations you can actually get data for, and check how far each is from Queensberry and whether it
  sits on the valley floor or an exposed terrace, since that changes how to read its corrections. Weights are in `STATIONS`.
- **WU rainfall** (only if WU is used): `precipTotal` can be hourly or a daily running total. The code detects which, and
  you can force it with a `WU_PRECIP_MODE` env var (`hourly` or `cumulative`).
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
| `data/` | public CSV logs: raw model forecasts and scorecard history (no MetService-derived forecasts or readings) |
| `private_data/` | NOT in git: observation log and corrected-forecast log, kept in the GitHub Actions cache |
| `private_site/` | NOT published: the full forecast dashboard (`docs/private/index.html`) and its data, rebuilt each run |
| `tests/` | offline tests on synthetic data: `python -m pytest -q tests` |

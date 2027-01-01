# Queensberry micro-forecast

A free, cloud-only 48-hour forecast for Queensberry (Wanaka, about 500 m), corrected against nearby Weather
Underground (WU) stations and scored against what actually happened. Nothing runs on your computer: GitHub Actions
does the work every hour and GitHub Pages hosts the phone dashboard.

## Current mode: corrected by three WU stations

| Station | Height | Weight | Notes |
|---|---|---|---|
| ICROMW58 | 480 m | 1.0 | closest in height |
| ICROMW66 | 462 m | 1.0 | |
| ICROMW76 | 341 m | 0.5 | well below the property, so less weight |
| ICROMW99 | 500 m | 2.0 once trained | own station (Ecowitt WS3900 + WS69), readings counted from 11:00 NZ on 25 Dec 2026. Zero weight until it has 72 matched hours, so it takes over gradually |

Your own station (ICROMW99) is read from Ecowitt.net instead of WU: its history is in 0.1 degree steps and arrives promptly, and it includes solar radiation (WU rounds to whole degrees and lags a few hours for this station). Repo secrets: `ECOWITT_APP_KEY`, `ECOWITT_API_KEY`, `ECOWITT_MAC`. Right now also uses Ecowitt's live reading (a few minutes old).

Settings live in `src/config.py` (`STATIONS`, `LOCATION`, `OBS_SOURCE`, `APPLY_CORRECTIONS`). The repo secret
`WU_API_KEY` holds the WU key. Without it the dashboard falls back to raw models.

Station temperature and dew point are shifted to the property height (6.5 C per km, `LAPSE`) before fitting, so a
lower station does not make the Queensberry forecast too warm.

## What it does each hour

1. Pulls the last 2 days of hourly observations from each station (the first run backfills 60 days, slowly, to stay
   under WU's rate limit).
2. Pulls ECMWF, ICON and GFS forecasts from Open-Meteo for Queensberry and blends them, weighting each model by its accuracy against the stations over the last 30 days (separately for temperature, wind, gusts and direction; no model below about 10%). In a 30-day out-of-sample test this cut the temperature error from 1.9 to 1.55 C. The accuracy table's plain "blend" row stays equal-weight, as the baseline.
3. Fits a local correction per station on the last 60 days (archived model forecasts vs station observations):
   - **Temperature**: ridge regression on hour of day, sun angle, cloud, wind and a clear-calm-night cooling index (frost hollows).
   - **Wind and gusts**: ratio per 45-degree wind direction, separately for day and night (valley drainage vs foehn).
   - **Wind direction**: offset per sector. **Rain**: calibrated probability from how many models say wet.
   Each piece stays at "no change" until it has at least 72 matched hours.
4. **Nowcast nudge**: each station's recent error (its newest readings minus what the correction said for those hours) is
   added to the next hours' temperature and fades away over about 6 h (`NOWCAST_TAU_H`). A 30-day backtest cut the 1-hour error
   from about 1.1 to 0.8 C. Stations with no reading in the last 6 h are skipped. The accuracy log scores the correction without the nudge.
5. Takes the weighted mean of the stations as the Queensberry forecast.
6. Every 6 hours, logs the forecast it issued (`data/forecast_*_log.csv`). Later runs score those snapshots against
   observations and publish the scorecard: raw models vs blend vs corrected vs persistence, by lead time.

Cloud cover is the raw model average. It will be corrected from the WS69 solar sensor once the own station reports.

### Dashboard

- **Right now** (top): only your own station (`LIVE_STATION` in `src/config.py`, ICROMW99), laid out with blanks until its feed is running. It compares each reading with what the forecast said for that hour.
- **Next 24 h / 48 h** section under it (toggle and summary tiles; the 48 h view splits each tile into the first and second 24 h) and a **Show each model** switch (the toggle and a *Show each model* switch are remembered on the phone). Charts also show the last
  12-24 h so forecast and observations can be compared; the past part of each line is the corrected forecast re-run on archived model data.
- **Wind type** tile: flags a likely or possible nor'wester (foehn) from the corrected wind direction, speed and gusts (`FOEHN` in `src/config.py`), plus whether the stations show it active now. NW cells appear in the hour-by-hour strip. On these days the models tend to run too cold.
- **What the local correction is doing**: corrected minus raw, overnight and daytime temperature, wind, gusts, rain chance.
- **Hour by hour** scrolling strip, and **Station by station** chart (each station's own forecast line against its readings).
- Temperature, wind and rain charts show corrected, raw blend, each model, model spread and observations together.

The dashboard also shows official MetService warnings for Otago (attributed, CC BY 4.0), a written 48-hour summary,
charts with raw models dashed beside corrected values, and a wind-direction fingerprint.

## Setup (about 10 minutes)

1. **Create a public GitHub repository** (free Pages needs a public repo) and upload this folder.
2. **Turn on Pages**: Settings > Pages > Source: **GitHub Actions**.
3. **Add the secret**: Settings > Secrets and variables > Actions > New repository secret, name `WU_API_KEY`.
4. **Run `smoke-test`** (Actions tab) and read its output, then run `forecast` once by hand. After that it runs hourly.
   The dashboard is at `https://<your-username>.github.io/<repo-name>/`. On a phone, use Share > Add to Home Screen.

## Reading the scorecard honestly

- Score = error against the stations, so it measures "does it match what the stations recorded", not truth at your gate.
- The correction is trained on archived forecasts from roughly 0-24 h ahead, so check the 25-48 h columns: that is where skill is hardest.
- The **clear calm night** row scores only frost-prone hours, where the correction should win. If corrected is worse than the raw blend, it isn't earning its keep.
- Summer data teaches little about frost. The 60-day window adapts as autumn arrives.

## Known assumptions

- **Forecast point**: `LOCATION` is rounded to about 1 km because this repo is public. Open-Meteo's grid is about 10 km, so this costs nothing.
- **Station weights and heights** are judgement calls. Check each station's scorecard before trusting its weight; a station on an exposed terrace behaves differently from a valley-floor one.
- **WU rainfall**: `precipTotal` can be hourly or a daily running total. The code detects which; force it with `WU_PRECIP_MODE` (`hourly` or `cumulative`).
- **Schedules**: GitHub may run the hourly job late or skip one. The dashboard warns when data is over 3 hours old.

## MetService data

Earlier versions corrected the forecast with MetService Weather Stations API (beta) readings from Cluden Hill (NZCLX).
MetService's beta terms do not allow a corrected forecast built from their data to be published, so the live forecast
now uses WU stations only. The adapter (`src/metservice.py`, key `MET_API_KEY`) and `met-probe` workflow remain for
private evaluation: set `OBS_SOURCE = "metservice"` to use them again. Do not publish a forecast corrected with
MetService data. Readings in `data/obs_log.csv` are not committed (git-ignored, cached in Actions only).

## Files

| Path | Purpose |
|---|---|
| `src/run.py` | hourly job |
| `src/openmeteo.py`, `src/wu.py`, `src/metservice.py`, `src/alerts.py` | data sources |
| `src/correct.py` | local bias correction |
| `src/verify.py` | scorecard |
| `src/narrative.py` | written 48-hour summary |
| `src/smoke.py`, `src/bootstrap.py`, `src/met_probe.py` | first-run and probe tools |
| `docs/index.html` | dashboard (reads `data/latest.json`: `hourly`, `past`, `obs_qb`, `recent_obs`) (copied to the published site each run) |
| `data/` | append-only CSV logs (raw forecasts, corrected forecasts, scorecard history) |
| `tests/` | offline tests on synthetic data: `python -m pytest -q tests` |


## Rain check

The dashboard has a "Rain: what fell vs what was forecast" card. For each of the last 10 days it compares the own station's measured rain (mm and wet hours, from the own station ICROMW99 only) with the forecast issued the evening before (mm, expected wet hours and peak chance), using only hours that have readings. Built by `rain_check` in `src/run.py` into `data/rain.json`.

## Keeping the logs safe

The station readings (`obs_log.csv`) and the cached model history (`hist_cache.csv`) are not committed to this public repo. They live in the Actions cache and, once the `DATA_REPO_TOKEN` secret exists, in the private repo `LordRobson/queensberry-data`. Each run restores from that repo (it wins over the cache), and pushes the updated files back, so the logs keep full git history. The code also refuses to overwrite an unreadable log, writes atomically, keeps a `.bak`, re-reads your station's whole history once a day and logs any missing hours (`gaps.json`).

To set it up: create the private repo `queensberry-data` (add a README so it isn't empty), make a fine-grained token limited to that repo with Contents: read and write, and add it to this repo as the secret `DATA_REPO_TOKEN`.

"""Hourly job: ingest obs -> fetch models -> fit + apply corrections -> log -> verify -> build dashboard."""
import json
import shutil
import sys

import numpy as np
import pandas as pd

from . import config as C
from . import alerts, metservice, narrative, openmeteo, store, verify, wu
from .correct import Corrector, SECTOR_NAMES, sector

OBS_LOG = C.PRIVATE_DATA / "obs_log.csv"
RAW_LOG = C.DATA / "forecast_raw_log.csv"
CORR_LOG = C.PRIVATE_DATA / "forecast_corr_log.csv"
LEGACY_CORR_LOG = C.DATA / "forecast_corr_log.csv"   # used to live in git; moved private on 2026-12-22 (MetService terms)
HISTORY = C.DATA / "scorecard_history.csv"


def log(msg):
    print(msg, flush=True)


def ingest_obs():
    src = metservice if C.OBS_SOURCE == "metservice" else wu
    key = src.key_from_env()
    if not key:
        log(f"{'MET_API_KEY' if src is metservice else 'WU_API_KEY'} not set: skipping observation ingest (forecasts stay uncorrected).")
        return
    have = store.read(OBS_LOG, ["time_utc"])
    for st in C.STATIONS:
        try:
            if src is metservice:
                # the API keeps 60 days: rebuild from scratch if our private log is empty, otherwise top up
                known = len(have[have["station"] == st]) if len(have) else 0
                new = metservice.recent(st, key, days=2 if known else 60)
            else:
                new = wu.recent(st, key)
            store.append(OBS_LOG, new, ["time_utc", "station"], ["time_utc"])
            log(f"{st}: {len(new)} hourly obs fetched")
        except Exception as e:  # one bad station must not stop the run
            log(f"{st}: obs ingest failed: {e}")


def training_frame(obs_st, hist_blend, now):
    if hist_blend is None or len(obs_st) == 0:
        return pd.DataFrame()
    o = obs_st.set_index("time_utc")[wu.OBS_COLS].add_prefix("o_")
    tr = hist_blend.join(o, how="inner")
    return tr[tr.index >= now - pd.Timedelta(days=C.TRAIN_DAYS)]


def combine(per_station):
    """Weighted mean of the per-station corrected forecasts = the Queensberry forecast."""
    w = pd.Series({s: C.STATIONS[s]["weight"] for s in per_station})
    w = w / w.sum()
    idx = next(iter(per_station.values())).index
    out = pd.DataFrame(index=idx)
    for v in ["temp", "wind", "gust", "p_rain"]:
        out[v] = sum(per_station[s][v] * w[s] for s in per_station)
    u = sum(np.sin(np.deg2rad(per_station[s]["wdir"])) * w[s] for s in per_station)
    c = sum(np.cos(np.deg2rad(per_station[s]["wdir"])) * w[s] for s in per_station)
    out["wdir"] = (np.degrees(np.arctan2(u, c)) + 360) % 360
    return out


def frost_level(temp, wind, cloud):
    if temp <= 0:
        return 2
    if temp <= 2.5 and wind <= 10 and cloud <= 60:
        return 1
    return 0


def r(x, n=1):
    return None if x is None or pd.isna(x) else round(float(x), n)


def build_site(now, fc, blend, per_station, qb, correctors, obs):
    for d in (C.SITE, C.PRIVATE_SITE):
        (d / "data").mkdir(parents=True, exist_ok=True)
    hourly = []
    for t in qb.index:
        b, q = blend.loc[t], qb.loc[t]
        hourly.append({
            "t": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "temp_raw": r(b["temp"]), "temp": r(q["temp"]), "temp_sd": r(b["temp_sd"]),
            "wind_raw": r(b["wind"]), "wind": r(q["wind"]),
            "gust_raw": r(b["gust"]), "gust": r(q["gust"]),
            "wdir_raw": r(b["wdir"], 0), "wdir": r(q["wdir"], 0),
            "cloud": r(b["cloud"], 0), "rain_mm": r(b["precip"], 2),
            "p_rain_raw": r(b["p_rain_raw"], 2), "p_rain": r(q["p_rain"], 2),
            "frost": frost_level(q["temp"], q["wind"], b["cloud"] if pd.notna(b["cloud"]) else 50),
            "stations": {s: {"temp": r(per_station[s].loc[t, "temp"]), "wind": r(per_station[s].loc[t, "wind"]),
                             "gust": r(per_station[s].loc[t, "gust"])} for s in per_station},
        })
    recent = {}
    if len(obs) and C.OBS_SOURCE != "metservice":   # MetService terms: raw observations are never republished
        cutoff = now - pd.Timedelta(hours=36)
        for st, g in obs[obs["time_utc"] >= cutoff].groupby("station"):
            recent[st] = [{"t": row.time_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "temp": r(row.temp), "wind": r(row.wind),
                           "gust": r(row.gust), "wdir": r(row.wdir, 0), "precip": r(row.precip, 2)}
                          for row in g.itertuples()]
    latest = {
        "generated_at": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "issue_time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "location": C.LOCATION, "tz": C.TZ,
        "models": list(C.MODELS),
        "stations": {s: {"weight": C.STATIONS[s]["weight"], **correctors[s].summary()} for s in per_station},
        "hourly": hourly,
        "recent_obs": recent,
        # test mode: observations from a far-away station are logged and scored but never adjust the forecast
        "obs_private": C.OBS_SOURCE == "metservice",   # readings exist but may not be shown (MetService terms)
        "obs_test": {"stations": list(C.STATIONS), "source": C.OBS_SOURCE} if not C.APPLY_CORRECTIONS and len(obs) else None,
    }
    try:
        corrected = any(v.get("active") for v in latest["stations"].values())
        latest["narrative"] = narrative.build(hourly, corrected=corrected)
    except Exception as e:                      # the story is a nicety, never let it stop the forecast
        log(f"narrative failed: {e!r}")
        latest["narrative"] = {}
    # MetService terms: a forecast corrected with their data is our own forecast and may not be published.
    # The full forecast, narrative and dashboard go to the private folder only; the public site gets no forecast values.
    (C.PRIVATE_SITE / "data" / "latest.json").write_text(json.dumps(latest, separators=(",", ":")))
    shutil.copy(C.STATIC / "private" / "index.html", C.PRIVATE_SITE / "index.html")
    public = {k: latest[k] for k in ("generated_at", "issue_time", "location", "tz", "models", "stations", "obs_private")}
    (C.SITE / "data" / "latest.json").write_text(json.dumps(public, separators=(",", ":")))
    shutil.copy(C.STATIC / "index.html", C.SITE / "index.html")


def maybe_log(now, fc, blend, per_station):
    """One snapshot per 6h slot, stamped with the actual issue hour so lead times stay honest."""
    slot = now.floor(f"{C.LOG_SLOT_HOURS}h")
    raw = store.read(RAW_LOG, ["issue_time", "valid_time"])
    if len(raw) and ((raw["issue_time"] >= slot) & (raw["issue_time"] <= now)).any():
        return
    raw_new = fc.reset_index()
    raw_new.insert(0, "issue_time", now)
    raw_new.insert(2, "lead_h", ((raw_new["valid_time"] - now) / pd.Timedelta(hours=1)).round().astype(int))
    store.append(RAW_LOG, raw_new, ["issue_time", "valid_time"], ["issue_time", "valid_time"])
    rows = []
    for st, df in per_station.items():
        x = df[["temp", "wind", "gust", "wdir", "p_rain", "corrected"]].reset_index()
        x.insert(0, "issue_time", now)
        x.insert(2, "lead_h", ((x["valid_time"] - now) / pd.Timedelta(hours=1)).round().astype(int))
        x.insert(3, "station", st)
        rows.append(x)
    store.append(CORR_LOG, pd.concat(rows), ["issue_time", "valid_time", "station"], ["issue_time", "valid_time"])
    log(f"logged forecast snapshot for {now:%Y-%m-%d %H:%M}Z")


def weekly(sc, now):
    local = now.tz_convert(C.TZ)
    if local.weekday() != 0 or not sc.get("skill"):
        return
    date = local.strftime("%Y-%m-%d")
    hist = store.read(HISTORY)
    if len(hist) and (hist["date"] == date).any():
        return
    rows = [{"date": date, "var": s["var"], "bucket": s["bucket"], "metric": s["metric"], "blend": s["blend"],
             "corrected": s["corrected"], "improvement_pct": s["improvement_pct"], "n": s["n"]} for s in sc["skill"]]
    store.append(HISTORY, pd.DataFrame(rows), ["date", "var", "bucket"])
    (C.DATA / "weekly_scorecard.md").write_text(verify.weekly_markdown(sc))
    log("weekly scorecard written")


def main():
    C.DATA.mkdir(exist_ok=True)
    C.PRIVATE_DATA.mkdir(exist_ok=True)
    if LEGACY_CORR_LOG.exists():      # one-off move out of the public repo, keeping the scoring history
        if not CORR_LOG.exists():
            shutil.copy(LEGACY_CORR_LOG, CORR_LOG)
        LEGACY_CORR_LOG.unlink()
    now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
    ingest_obs()
    obs = store.read(OBS_LOG, ["time_utc"])

    fc_all = openmeteo.fetch_forecast()
    fc = fc_all[(fc_all.index > now) & (fc_all.index <= now + pd.Timedelta(hours=C.FORECAST_HOURS))]
    blend = openmeteo.blend(fc)

    try:
        hist = openmeteo.blend(openmeteo.fetch_history(now - pd.Timedelta(days=C.TRAIN_DAYS), now))
    except Exception as e:
        log(f"history fetch failed, corrections stay at last known state (identity): {e}")
        hist = None

    per_station, correctors = {}, {}
    for st in C.STATIONS:
        obs_st = obs[obs["station"] == st] if len(obs) else pd.DataFrame()
        cor = Corrector().fit(training_frame(obs_st, hist, now)) if C.APPLY_CORRECTIONS else Corrector()
        per_station[st] = cor.apply(blend)
        correctors[st] = cor
        log(f"{st}: trained on {cor.n_train} hours, active: {sorted(cor.p) or 'none (raw passthrough)'}")
    qb = combine(per_station)

    maybe_log(now, fc, blend, per_station)

    raw_log = store.read(RAW_LOG, ["issue_time", "valid_time"])
    corr_log = store.read(CORR_LOG, ["issue_time", "valid_time"])
    sc = verify.scorecard(raw_log, corr_log, obs) if len(raw_log) and len(obs) else {"rows": [], "skill": []}
    build_site(now, fc, blend, per_station, qb, correctors, obs)
    for d in (C.SITE, C.PRIVATE_SITE):
        (d / "data" / "scorecard.json").write_text(json.dumps(sc, separators=(",", ":"), default=float))
    try:
        warn = alerts.fetch_alerts()
    except Exception as e:  # fetch_alerts should never raise, but warnings must never break the forecast
        warn = {"ok": False, "error": f"{type(e).__name__}: {e}", "items": []}
    for d in (C.SITE, C.PRIVATE_SITE):
        (d / "data" / "warnings.json").write_text(json.dumps(warn, separators=(",", ":")))
    log(f"warnings: ok={warn.get('ok')} feed_entries={warn.get('n_feed_entries')} for_otago={len(warn.get('items', []))}"
        + (f" error={warn.get('error')}" if warn.get("error") else ""))
    weekly(sc, now)
    log("done")


if __name__ == "__main__":
    sys.exit(main())

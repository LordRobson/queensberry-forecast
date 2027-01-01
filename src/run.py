"""Hourly job: ingest obs -> fetch models -> fit + apply corrections -> log -> verify -> build dashboard."""
import json
import shutil
import sys

import numpy as np
import pandas as pd

from . import ecowitt, config as C
from . import alerts, metservice, narrative, openmeteo, store, verify, wu
from .correct import Corrector, SECTOR_NAMES, sector

OBS_LOG = C.DATA / "obs_log.csv"
HIST_STATE = {"ok": True}     # False when the model-history call failed and nothing cached could stand in
RAW_LOG = C.DATA / "forecast_raw_log.csv"
CORR_LOG = C.DATA / "forecast_corr_log.csv"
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
                # WU allows ~30 calls a minute: backfill slowly the first time, top up quickly afterwards
                known = len(have[have["station"] == st]) if len(have) else 0
                since = C.STATIONS[st].get("since")
                days = 2 if known else C.TRAIN_DAYS
                if since:   # a new station only needs history back to its start date
                    days = min(days, int((pd.Timestamp.now(tz="UTC") - pd.Timestamp(since)).days) + 2)
                if C.STATIONS[st].get("source") == "ecowitt" and ecowitt.creds():
                    # own station: Ecowitt.net has it in 0.1 degree steps and promptly (WU history rounds and lags a few hours)
                    now_u = pd.Timestamp.now(tz="UTC")
                    mine = have[have["station"] == st]["time_utc"] if len(have) else []
                    first = pd.Timestamp(min(mine)) if len(mine) else None
                    sweep = now_u.hour == 3          # once a day, re-sweep the whole history from its start so an old gap can heal
                    if since and (sweep or first is None or first > pd.Timestamp(since) + pd.Timedelta(hours=6)):
                        # the log is empty or missing the start (cache lost): rebuild from `since`, in chunks the Ecowitt API accepts
                        parts, t = [], pd.Timestamp(since)
                        while t < now_u:
                            parts.append(ecowitt.hourly(st, t, min(t + pd.Timedelta(days=4), now_u)))
                            t += pd.Timedelta(days=4)
                        parts = [x for x in parts if len(x)]
                        new = pd.concat(parts) if parts else pd.DataFrame(columns=ecowitt.HOURLY_COLS)
                    else:
                        t0 = max(pd.Timestamp(since), now_u - pd.Timedelta(days=5)) if since else now_u - pd.Timedelta(days=5)
                        new = ecowitt.hourly(st, t0)
                else:
                    new = wu.recent(st, key, days=days, pause=0.3 if (known or days <= 3) else 2.2, fill_plain=bool(since))
                if since and len(new):
                    new = new[new["time_utc"] > pd.Timestamp(since)]     # hours are labelled by their end, so > keeps only data after `since`
            store.append(OBS_LOG, new, ["time_utc", "station"], ["time_utc"])
            log(f"{st}: {len(new)} hourly obs fetched")
        except Exception as e:  # one bad station must not stop the run
            log(f"{st}: obs ingest failed: {e}")


NOWCAST_TAU_H = 6.0     # the recent-error adjustment fades with this time constant (backtest: best at 6 h)
NOWCAST_MAX_AGE_H = 6   # ignore a station whose newest reading is older than this


def nowcast(per_station, correctors, hist, obs_adj, now):
    """Carry each station's recent error (reading minus what its corrected forecast said for that hour) forward:
    temperature += mean error over its last readings * exp(-hours since that reading / tau). Stations that went quiet are skipped."""
    info = {}
    if hist is None or not len(obs_adj):
        return per_station, info
    out = {}
    for st, df in per_station.items():
        o = obs_adj[obs_adj["station"] == st].drop_duplicates("time_utc").set_index("time_utc")["temp"].dropna()
        o = o[o.index <= now]
        if not len(o) or (now - o.index.max()) > pd.Timedelta(hours=NOWCAST_MAX_AGE_H):
            out[st] = df
            continue
        t_last = o.index.max()
        win = hist.index[(hist.index > t_last - pd.Timedelta(hours=4)) & (hist.index <= t_last)]
        res = (o.reindex(win) - correctors[st].apply(hist.loc[win])["temp"]).dropna()
        if len(res) < 2:
            out[st] = df
            continue
        adj = float(res.mean())
        d = df.copy()
        hrs = (d.index - t_last) / pd.Timedelta(hours=1)
        d["temp"] = d["temp"] + adj * np.exp(-np.clip(hrs, 0, None) / NOWCAST_TAU_H)
        out[st] = d
        info[st] = {"adj": round(adj, 2), "as_of": t_last.strftime("%Y-%m-%dT%H:%M:%SZ")}
    return out, info


def live_station(now):
    """Latest readings from the owner's own station, for the 'Right now' panel. Empty until its feed is running."""
    cfg = getattr(C, "LIVE_STATION", None)
    if not cfg:
        return None
    out = {"station": cfg["id"], "elev": cfg.get("elev"), "obs": []}
    key = wu.key_from_env()
    if not key and not ecowitt.creds():
        return out
    try:
        df = wu.recent(cfg["id"], key, days=2, fill_plain=True) if key else pd.DataFrame({c: pd.Series([], dtype="float64") for c in ["temp", "rh", "wind", "gust", "wdir", "precip"]} | {"time_utc": pd.to_datetime([], utc=True)})
        df = df[df["time_utc"] >= now - pd.Timedelta(hours=36)]
        since = C.STATIONS.get(cfg["id"], {}).get("since")
        if since:   # nothing before install and calibration finished
            df = df[df["time_utc"] > pd.Timestamp(since)]
        out["obs"] = [{"t": x.time_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "temp": r(x.temp), "rh": r(x.rh, 0), "wind": r(x.wind),
                       "gust": r(x.gust), "wdir": r(x.wdir, 0), "precip": r(x.precip, 2)} for x in df.itertuples()]
        cur = ecowitt.fetch_current() or wu.fetch_current(cfg["id"], key)   # newest reading, minutes old (Ecowitt also has solar)
        if cur and (not since or cur["t"] >= pd.Timestamp(since)) and cur["temp"] is not None:
            out["obs"].append({"t": cur["t"].strftime("%Y-%m-%dT%H:%M:%SZ"), "temp": r(cur["temp"]), "rh": r(cur["rh"], 0), "wind": r(cur["wind"]),
                               "gust": r(cur["gust"]), "wdir": r(cur["wdir"], 0), "precip": r(cur["precip"], 1),
                               "solar": r(cur.get("solar"), 0), "current": True})
    except Exception as e:
        log(f"{cfg['id']}: live readings unavailable: {e}")
    return out


def training_frame(obs_st, hist_blend, now):
    if hist_blend is None or len(obs_st) == 0:
        return pd.DataFrame()
    o = obs_st.set_index("time_utc")[wu.OBS_COLS].add_prefix("o_")
    tr = hist_blend.join(o, how="inner")
    return tr[tr.index >= now - pd.Timedelta(days=C.TRAIN_DAYS)]


def to_property_height(obs):
    """Shift station temperature and dew point to the property elevation so stations at other heights are comparable."""
    if not len(obs):
        return obs
    obs = obs.copy()
    shift = obs["station"].map(lambda s: (C.STATIONS.get(s, {}).get("elev", C.LOCATION["elev"]) - C.LOCATION["elev"]) * C.LAPSE)
    for c in ("temp", "dew"):
        obs[c] = obs[c] + shift   # station below the property is warmer: shift is negative, so this cools it
    return obs


def weights_for(correctors):
    """Station weights from config. A station with a start date (the owner's new one) counts for nothing until its own
    correction has enough matched hours, so a half-trained station never drags the forecast back to the raw models."""
    w = {}
    for s, c in correctors.items():
        cfg = C.STATIONS[s]
        w[s] = cfg["weight"] if (not cfg.get("since") or c.n_train >= C.MIN_OBS_HOURS) else 0.0
    if not any(w.values()):
        w = {s: C.STATIONS[s]["weight"] for s in correctors}
    return w


def combine(per_station, weights=None):
    """Weighted mean of the per-station corrected forecasts = the Queensberry forecast."""
    w = pd.Series(weights if weights is not None else {s: C.STATIONS[s]["weight"] for s in per_station})
    w = w.reindex(list(per_station)).fillna(0.0)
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


def foehn_level(wdir, wind, gust):
    """0 none, 1 possible, 2 likely: a strong north-westerly, the wind that warms and dries Wanaka (the nor'wester foehn)."""
    F = C.FOEHN
    if wdir is None or pd.isna(wdir) or not (F["dir_min"] <= wdir <= F["dir_max"]):
        return 0
    wind = 0 if wind is None or pd.isna(wind) else wind
    gust = 0 if gust is None or pd.isna(gust) else gust
    if wind >= F["wind_likely"] or gust >= F["gust_likely"]:
        return 2
    if wind >= F["wind_possible"] or gust >= F["gust_possible"]:
        return 1
    return 0


def r(x, n=1):
    return None if x is None or pd.isna(x) else round(float(x), n)


MODEL_VARS = ["temp", "wind", "gust"]


def models_at(raw, t):
    """Each model's own raw value for temp, wind and gust at time t, for the 'show each model' lines."""
    out = {}
    for v in MODEL_VARS:
        d = {}
        for m in C.MODELS:
            col = f"{v}|{m}"
            if raw is not None and col in raw.columns and t in raw.index:
                d[m] = r(raw.loc[t, col])
        out[v] = d
    return out


def hour_row(t, b, q, per_station, raw):
    return {
        "t": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "temp_raw": r(b["temp"]), "temp": r(q["temp"]), "temp_sd": r(b["temp_sd"]),
        "wind_raw": r(b["wind"]), "wind": r(q["wind"]),
        "gust_raw": r(b["gust"]), "gust": r(q["gust"]),
        "wdir_raw": r(b["wdir"], 0), "wdir": r(q["wdir"], 0),
        "cloud": r(b["cloud"], 0), "rain_mm": r(b["precip"], 2),
        "p_rain_raw": r(b["p_rain_raw"], 2), "p_rain": r(q["p_rain"], 2),
        "foehn": foehn_level(q["wdir"], q["wind"], q["gust"]),
        "frost": frost_level(q["temp"], q["wind"], b["cloud"] if pd.notna(b["cloud"]) else 50),
        "stations": {s: {"temp": r(per_station[s].loc[t, "temp"]), "wind": r(per_station[s].loc[t, "wind"]),
                         "gust": r(per_station[s].loc[t, "gust"])} for s in per_station},
        "m": models_at(raw, t),
    }


def build_past(now, hist_raw, hist, correctors, hours=24):
    """What the corrected models say for the last `hours` hours (re-run on archived model data), so the charts can show
    forecast and observation side by side and the live panel can say how far a reading is from the forecast."""
    if hist is None or not len(hist) or not correctors:
        return []
    h = hist[(hist.index > now - pd.Timedelta(hours=hours)) & (hist.index <= now)]
    if not len(h):
        return []
    per = {s: c.apply(h) for s, c in correctors.items()}
    qb = combine(per, weights_for(correctors))
    return [hour_row(t, h.loc[t], qb.loc[t], per, hist_raw) for t in qb.index]


def obs_combined(obs_adj):
    """Weighted station average per hour, with temperature and dew point already shifted to the property height."""
    out = []
    if not len(obs_adj):
        return out
    for t, g in obs_adj.groupby("time_utc"):
        w = g["station"].map(lambda s: C.STATIONS.get(s, {}).get("weight", 1.0)).astype(float)
        row = {"t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "n": int(len(g))}
        for v in ["temp", "wind", "gust"]:
            ok = g[v].notna()
            row[v] = r((g.loc[ok, v] * w[ok]).sum() / w[ok].sum()) if ok.any() else None
        ok = g["wdir"].notna()
        if ok.any():
            u = (np.sin(np.deg2rad(g.loc[ok, "wdir"])) * w[ok]).sum()
            c = (np.cos(np.deg2rad(g.loc[ok, "wdir"])) * w[ok]).sum()
            row["wdir"] = r((np.degrees(np.arctan2(u, c)) + 360) % 360, 0)
        else:
            row["wdir"] = None
        out.append(row)
    return out


def gap_report(obs, now, days=14):
    """Missing hourly readings per station over the last `days` (not before the station's start), for the run log and gaps.json."""
    out = {}
    end = now.floor("h")
    for st, cfg in C.STATIONS.items():
        t0 = max(end - pd.Timedelta(days=days), pd.Timestamp(cfg["since"]).ceil("h") if cfg.get("since") else end - pd.Timedelta(days=days))
        want = pd.date_range(t0 + pd.Timedelta(hours=1), end, freq="h")
        have = set(obs.loc[obs["station"] == st, "time_utc"]) if len(obs) else set()
        miss = [t for t in want if t not in have]
        longest = run_ = 0
        for t in want:
            run_ = run_ + 1 if t not in have else 0
            longest = max(longest, run_)
        out[st] = {"expected": len(want), "missing": len(miss), "longest_gap_h": longest,
                   "first_missing": miss[0].strftime("%Y-%m-%dT%H:%MZ") if miss else None}
    return out


def rain_check(raw_log, corr_log, obs, now, days=10):
    """Per NZ day: rain your own station measured against the forecast issued the evening before, over the hours that have observations."""
    if not len(obs) or not len(raw_log):
        return {"days": []}
    o = obs.dropna(subset=["precip"]).copy()
    if not len(o):
        return {"days": []}
    hourly = o[o["station"] == C.LIVE_STATION["id"]].groupby("time_utc")["precip"].sum()      # your own station only
    if not len(hourly):
        return {"days": []}
    raw = raw_log.copy()
    pc = [c for c in raw.columns if c.startswith("precip|")]
    raw["mm"] = raw[pc].mean(axis=1)
    cl = corr_log[corr_log["station"].isin(C.STATIONS)] if len(corr_log) else corr_log
    out = []
    local = hourly.index.tz_convert(C.TZ)
    for day in sorted(set(local.strftime("%Y-%m-%d")))[-days:]:
        d0 = pd.Timestamp(day, tz=C.TZ)
        d1 = d0 + pd.Timedelta(days=1)
        hrs = hourly[(hourly.index > d0.tz_convert("UTC")) & (hourly.index <= d1.tz_convert("UTC"))]
        if len(hrs) < 3:
            continue
        issue = raw_log[raw_log["issue_time"] < d0.tz_convert("UTC")]["issue_time"].max() if (raw_log["issue_time"] < d0.tz_convert("UTC")).any() else None
        row = {"date": day, "hours": int(len(hrs)), "obs_mm": r(hrs.sum(), 1), "obs_wet_h": int((hrs >= C.WET_MM).sum()),
               "fc_mm": None, "fc_wet_h": None, "fc_peak": None}
        if issue is not None and pd.notna(issue):
            f = raw[(raw["issue_time"] == issue) & raw["valid_time"].isin(hrs.index)]
            if len(f):
                row["fc_mm"] = r(f["mm"].sum(), 1)
            c = cl[(cl["issue_time"] == issue) & cl["valid_time"].isin(hrs.index)] if len(cl) else cl
            if len(c):
                pm = c.groupby("valid_time")["p_rain"].mean()
                row["fc_wet_h"] = r(pm.sum(), 1)
                row["fc_peak"] = r(pm.max(), 2)
            row["issued"] = issue.strftime("%Y-%m-%dT%H:%MZ")
        out.append(row)
    return {"days": out[::-1], "wet_mm": C.WET_MM}


def build_site(now, fc, blend, per_station, qb, correctors, obs, hist_raw=None, hist=None, live=None, nowcast_info=None, model_w=None):
    C.SITE.mkdir(parents=True, exist_ok=True)
    (C.SITE / "data").mkdir(exist_ok=True)
    hourly = [hour_row(t, blend.loc[t], qb.loc[t], per_station, fc) for t in qb.index]
    recent = {}
    if len(obs) and C.OBS_SOURCE != "metservice":   # MetService terms: raw observations are never republished
        cutoff = now - pd.Timedelta(hours=36)
        adj_t = to_property_height(obs).set_index(["time_utc", "station"])["temp"]
        for st, g in obs[obs["time_utc"] >= cutoff].groupby("station"):
            recent[st] = [{"t": row.time_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "temp": r(row.temp),
                           "temp_adj": r(adj_t.get((row.time_utc, st))), "wind": r(row.wind),
                           "gust": r(row.gust), "wdir": r(row.wdir, 0), "precip": r(row.precip, 2)}
                          for row in g.itertuples()]
    obs_qb = []
    if len(obs) and C.OBS_SOURCE != "metservice":
        adj = to_property_height(obs)
        obs_qb = obs_combined(adj[adj["time_utc"] >= now - pd.Timedelta(hours=36)])
    foehn_obs = None
    for o in reversed(obs_qb):
        if o["wind"] is not None and now - pd.Timestamp(o["t"]) <= pd.Timedelta(hours=4):
            foehn_obs = {"t": o["t"], "level": foehn_level(o["wdir"], o["wind"], o["gust"]), "wdir": o["wdir"], "wind": o["wind"], "gust": o["gust"]}
            break
    past = build_past(now, hist_raw, hist, correctors) if C.OBS_SOURCE != "metservice" else []   # MetService terms
    latest = {
        "generated_at": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "issue_time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "location": C.LOCATION, "tz": C.TZ, "history_ok": HIST_STATE["ok"],
        "models": list(C.MODELS),
        "stations": {s: {"weight": weights_for(correctors)[s], "elev": C.STATIONS[s].get("elev"), "own": bool(C.STATIONS[s].get("own")),
                         **correctors[s].summary()} for s in per_station},
        "hourly": hourly,
        "past": past,
        "obs_qb": obs_qb,
        "live": live,
        "nowcast": nowcast_info or {},
        "foehn_obs": foehn_obs,
        "model_weights": model_w,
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
    (C.SITE / "data" / "latest.json").write_text(json.dumps(latest, separators=(",", ":")))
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
    now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
    ingest_obs()
    obs_raw = store.read(OBS_LOG, ["time_utc"])
    if len(obs_raw):   # readings from before a station's start date (own station: before calibration) are never used
        for st_, cfg_ in C.STATIONS.items():
            if cfg_.get("since"):
                obs_raw = obs_raw[~((obs_raw["station"] == st_) & (obs_raw["time_utc"] <= pd.Timestamp(cfg_["since"])))]
    if len(obs_raw):   # stations no longer in use (for example the earlier MetService one) stay out of everything shown
        obs_raw = obs_raw[obs_raw["station"].isin(C.STATIONS)]
    obs = to_property_height(obs_raw)

    fc_all = openmeteo.fetch_forecast()
    fc = fc_all[(fc_all.index > now) & (fc_all.index <= now + pd.Timedelta(hours=C.FORECAST_HOURS))]
    try:
        hist_raw = openmeteo.fetch_history_cached(now - pd.Timedelta(days=C.TRAIN_DAYS), now, C.DATA / "hist_cache.csv")
        HIST_STATE["ok"] = True
    except Exception as e:
        log(f"history fetch failed, corrections stay at last known state (identity): {e}")
        hist_raw = None
        HIST_STATE["ok"] = False
    mw = openmeteo.model_weights(hist_raw, obs, now) if getattr(C, "WEIGHT_MODELS", True) else None
    if mw:
        log("model weights (temp/wind/gust/wdir): " + " | ".join(f"{v}: " + ", ".join(f"{m} {w:.2f}" for m, w in mw[v].items()) for v in ("temp", "wind", "gust", "wdir") if v in mw))
    blend = openmeteo.blend(fc, mw)
    hist = openmeteo.blend(hist_raw, mw) if hist_raw is not None else None

    per_station, correctors = {}, {}
    for st in C.STATIONS:
        obs_st = obs[obs["station"] == st] if len(obs) else pd.DataFrame()
        cor = Corrector().fit(training_frame(obs_st, hist, now)) if C.APPLY_CORRECTIONS else Corrector()
        per_station[st] = cor.apply(blend)
        correctors[st] = cor
        log(f"{st}: trained on {cor.n_train} hours, active: {sorted(cor.p) or 'none (raw passthrough)'}")
    maybe_log(now, fc, blend, per_station)          # the log scores the statistical correction on its own
    per_station, nowcast_info = nowcast(per_station, correctors, hist, obs, now)
    nowcast_info = {k: v for k, v in nowcast_info.items() if weights_for(correctors).get(k)}
    weights = weights_for(correctors)
    qb = combine(per_station, weights)

    raw_log = store.read(RAW_LOG, ["issue_time", "valid_time"])
    corr_log = store.read(CORR_LOG, ["issue_time", "valid_time"])
    if len(corr_log):
        corr_log = corr_log[corr_log["station"].isin(C.STATIONS)]
    sc = verify.scorecard(raw_log, corr_log, obs) if len(raw_log) and len(obs) else {"rows": [], "skill": []}
    build_site(now, fc, blend, per_station, qb, correctors, obs_raw, hist_raw, hist, live_station(now), nowcast_info, mw)
    (C.SITE / "data" / "scorecard.json").write_text(json.dumps(sc, separators=(",", ":"), default=float))
    try:
        gaps = gap_report(obs_raw, now)
        (C.SITE / "data" / "gaps.json").write_text(json.dumps(gaps, separators=(",", ":")))
        log("observation gaps (last 14 days): " + " | ".join(f"{k}: {v['missing']}/{v['expected']} missing, longest {v['longest_gap_h']} h" for k, v in gaps.items()))
    except Exception as e:
        log(f"gap report failed: {e!r}")
    try:
        (C.SITE / "data" / "rain.json").write_text(json.dumps(rain_check(raw_log, corr_log, obs, now), separators=(",", ":"), default=float))
    except Exception as e:
        log(f"rain check failed: {e!r}")
    try:
        warn = alerts.fetch_alerts()
    except Exception as e:  # fetch_alerts should never raise, but warnings must never break the forecast
        warn = {"ok": False, "error": f"{type(e).__name__}: {e}", "items": []}
    (C.SITE / "data" / "warnings.json").write_text(json.dumps(warn, separators=(",", ":")))
    log(f"warnings: ok={warn.get('ok')} feed_entries={warn.get('n_feed_entries')} for_otago={len(warn.get('items', []))}"
        + (f" error={warn.get('error')}" if warn.get("error") else ""))
    weekly(sc, now)
    log("done")


if __name__ == "__main__":
    sys.exit(main())

"""After-the-fact verification: every logged forecast is scored against station observations.

Methods compared: each raw model, the equal-weight blend, the locally corrected forecast, and persistence
(hold the last observation from issue time). Scores are computed only on rows where every method has a
forecast, so the comparison is like for like.
"""
import numpy as np
import pandas as pd

from . import config as C
from .correct import ang_diff, solar_elevation
from .openmeteo import blend

MODELS = list(C.MODELS)
METHODS = MODELS + ["blend", "corrected", "persistence"]
BUCKETS = [(1, 12, "1-12h"), (13, 24, "13-24h"), (25, 36, "25-36h"), (37, 48, "37-48h")]
VARS = ["temp", "wind", "gust", "wdir", "rain"]


def build_eval(raw_log, corr_log, obs_log):
    """One wide row per (station, issue_time, valid_time) with every method's forecast and the observation."""
    if len(raw_log) == 0 or len(obs_log) == 0:
        return pd.DataFrame()
    raw = raw_log.reset_index(drop=True)
    rb = blend(raw)
    base = raw[["issue_time", "valid_time", "lead_h"]].copy()
    for m in MODELS:
        for v in ["temp", "wind", "gust", "wdir"]:
            col = f"{v}|{m}"
            base[f"{v}__{m}"] = raw[col] if col in raw else np.nan
        pc = f"precip|{m}"
        base[f"rain__{m}"] = (raw[pc] >= C.WET_MM).astype(float).where(raw[pc].notna()) if pc in raw else np.nan
    for v in ["temp", "wind", "gust", "wdir"]:
        base[f"{v}__blend"] = rb[v]
    base["rain__blend"] = rb["p_rain_raw"]
    # Regime flag known at issue time (no hindsight): clear, calm night per the raw models.
    night = solar_elevation(pd.DatetimeIndex(raw["valid_time"])) < 0
    base["clear_calm_night"] = (night & (rb["cloud"].to_numpy() < 30) & (rb["wind"].to_numpy() < 8))

    frames = []
    for st in sorted(obs_log["station"].unique()):
        o = obs_log[obs_log["station"] == st].drop_duplicates("time_utc").set_index("time_utc").sort_index()
        ev = base.copy()
        ev["station"] = st
        at_valid = o.reindex(pd.DatetimeIndex(ev["valid_time"]))
        for src, dst in [("temp", "o_temp"), ("wind", "o_wind"), ("gust", "o_gust"), ("wdir", "o_wdir"), ("precip", "o_precip")]:
            ev[dst] = at_valid[src].to_numpy()
        at_issue = o.reindex(pd.DatetimeIndex(ev["issue_time"]), method="ffill", tolerance=pd.Timedelta("3h"))
        for v in ["temp", "wind", "gust", "wdir"]:
            ev[f"{v}__persistence"] = at_issue[v].to_numpy()
        ev["rain__persistence"] = (at_issue["precip"] >= C.WET_MM).astype(float).where(at_issue["precip"].notna()).to_numpy()
        if len(corr_log):
            c = corr_log[corr_log["station"] == st][["issue_time", "valid_time", "temp", "wind", "gust", "wdir", "p_rain"]]
            c = c.rename(columns={"temp": "temp__corrected", "wind": "wind__corrected", "gust": "gust__corrected",
                                  "wdir": "wdir__corrected", "p_rain": "rain__corrected"})
            ev = ev.merge(c, on=["issue_time", "valid_time"], how="left")
        else:
            for v in VARS:
                ev[f"{v}__corrected"] = np.nan
        frames.append(ev)
    return pd.concat(frames, ignore_index=True)


def _bucket_mask(ev, lo, hi):
    return (ev["lead_h"] >= lo) & (ev["lead_h"] <= hi)


def _score_rows(ev, var, bucket):
    """Rows of metrics for one variable and one lead bucket, on a common sample."""
    fcols = [f"{var}__{m}" for m in METHODS]
    if var == "temp":
        obs = ev["o_temp"]
    elif var == "wind":
        obs = ev["o_wind"]
    elif var == "gust":
        obs = ev["o_gust"]
    elif var == "wdir":
        obs = ev["o_wdir"].where(ev["o_wind"] >= 8)
    else:
        obs = (ev["o_precip"] >= C.WET_MM).astype(float).where(ev["o_precip"].notna())
    d = ev.assign(obs=obs)[fcols + ["obs"]].dropna()
    rows = []
    if len(d) == 0:
        return rows
    for m in METHODS:
        f = d[f"{var}__{m}"].to_numpy()
        o = d["obs"].to_numpy()
        row = {"var": var, "method": m, "bucket": bucket, "n": int(len(d))}
        if var in ("temp", "wind", "gust"):
            err = f - o
            row.update(mae=float(np.abs(err).mean()), bias=float(err.mean()))
        elif var == "wdir":
            err = ang_diff(f, o)
            row.update(mae=float(np.abs(err).mean()), bias=float(err.mean()))
        else:
            wet = o >= 0.5
            row.update(brier=float(((f - o) ** 2).mean()),
                       accuracy=float(((f >= 0.5) == wet).mean()),
                       pod=float(((f >= 0.5) & wet).sum() / wet.sum()) if wet.sum() else None,
                       wet_hours=int(wet.sum()))
        rows.append(row)
    return rows


def _frost_rows(ev, bucket):
    d = ev[["o_temp"] + [f"temp__{m}" for m in METHODS]].dropna()
    events = d["o_temp"] <= 0
    if len(d) == 0 or events.sum() == 0:
        return []
    rows = []
    for m in METHODS:
        warn = d[f"temp__{m}"] <= 0
        hits = int((warn & events).sum())
        false = int((warn & ~events).sum())
        rows.append({"var": "frost", "method": m, "bucket": bucket, "n": int(len(d)),
                     "events": int(events.sum()), "pod": hits / int(events.sum()),
                     "far": false / int(warn.sum()) if warn.sum() else None})
    return rows


def scorecard(raw_log, corr_log, obs_log):
    ev = build_eval(raw_log, corr_log, obs_log)
    out = {"generated_at": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
           "n_forecast_rows": int(len(ev)), "rows": [], "skill": []}
    if len(ev) == 0:
        return out
    out["issues"] = int(ev["issue_time"].nunique())
    out["first_issue"] = ev["issue_time"].min().strftime("%Y-%m-%dT%H:%MZ")
    out["last_issue"] = ev["issue_time"].max().strftime("%Y-%m-%dT%H:%MZ")
    buckets = [("all", 1, C.FORECAST_HOURS)] + [(b, lo, hi) for lo, hi, b in BUCKETS]
    for name, lo, hi in buckets:
        sub = ev[_bucket_mask(ev, lo, hi)]
        for v in VARS:
            out["rows"].extend(_score_rows(sub, v, name))
        out["rows"].extend(_frost_rows(sub, name))
        # the temperature correction targets clear calm nights (frost hollows), so score that regime on its own:
        # an overall MAE can hide a big win there, or a cost elsewhere.
        for r_ in _score_rows(sub[sub["clear_calm_night"]], "temp", name):
            out["rows"].append({**r_, "var": "temp_ccn"})
    # headline: how much the correction beats the raw blend (MAE, or Brier for rain)
    by = {(r["var"], r["method"], r["bucket"]): r for r in out["rows"]}
    for name, _, _ in buckets:
        for v in VARS + ["temp_ccn"]:
            a, b = by.get((v, "blend", name)), by.get((v, "corrected", name))
            if not a or not b:
                continue
            key = "brier" if v == "rain" else "mae"
            if a[key] is not None and a[key] > 0:   # a perfect (0.0) baseline has no meaningful % change
                out["skill"].append({"var": v, "bucket": name, "n": a["n"], "metric": key,
                                     "blend": a[key], "corrected": b[key],
                                     "improvement_pct": 100 * (a[key] - b[key]) / a[key]})
    return out


def weekly_markdown(sc):
    lines = [f"# Weekly scorecard ({sc.get('generated_at', '')})", ""]
    if not sc.get("skill"):
        return "\n".join(lines + ["Not enough verified forecasts yet."])
    lines += ["| variable | lead | metric | raw blend | corrected | change |", "|---|---|---|---|---|---|"]
    for s in sc["skill"]:
        lines.append(f"| {s['var']} | {s['bucket']} | {s['metric']} | {s['blend']:.2f} | {s['corrected']:.2f} | {s['improvement_pct']:+.0f}% |")
    lines += ["", "Positive change means the local correction beat the raw model blend."]
    return "\n".join(lines)

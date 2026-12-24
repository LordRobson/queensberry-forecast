"""One-off diagnostic: for the last hours, station readings vs what the raw models and the corrected forecast say,
then the next hours of each. Prints to the Actions log only; writes nothing."""
import pandas as pd
from . import config as C, openmeteo, store, wu
from .run import OBS_LOG, Corrector, combine, ingest_obs, to_property_height, training_frame

pd.set_option("display.width", 250); pd.set_option("display.max_columns", 30)
now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
ingest_obs()
obs_raw = store.read(OBS_LOG, ["time_utc"]); obs_raw = obs_raw[obs_raw["station"].isin(C.STATIONS)]
obs = to_property_height(obs_raw)
fc_all = openmeteo.fetch_forecast()
fc = fc_all[(fc_all.index > now) & (fc_all.index <= now + pd.Timedelta(hours=12))]
hist_raw = openmeteo.fetch_history(now - pd.Timedelta(days=C.TRAIN_DAYS), now); hist = openmeteo.blend(hist_raw)
blend = openmeteo.blend(fc)
loc = lambda ix: ix.tz_convert("Pacific/Auckland").strftime("%a %H:%M")
past_idx = hist.index[(hist.index > now - pd.Timedelta(hours=8)) & (hist.index <= now)]
cors, per_p, per_f = {}, {}, {}
for st in C.STATIONS:
    cors[st] = Corrector().fit(training_frame(obs[obs["station"] == st], hist, now))
    per_p[st] = cors[st].apply(hist.loc[past_idx]); per_f[st] = cors[st].apply(blend)
qp, qf = combine(per_p), combine(per_f)
print("\n=== PAST 8 h (NZ time). obs = station reading; obs500 = shifted to 500 m; rawblend = model blend; corr = corrected forecast ===")
for st in C.STATIONS:
    o = obs_raw[obs_raw["station"] == st].drop_duplicates("time_utc").set_index("time_utc")
    o5 = obs[obs["station"] == st].drop_duplicates("time_utc").set_index("time_utc")
    d = pd.DataFrame({"obs": o["temp"], "obs500": o5["temp"]}).reindex(past_idx)
    d["rawblend"] = hist.loc[past_idx, "temp"]; d["corr_st"] = per_p[st]["temp"]
    d.index = loc(d.index); print(f"-- {st} ({C.STATIONS[st]['elev']} m)"); print(d.round(1).to_string())
print("-- combined corrected (past):"); print(qp[["temp"]].round(1).T.set_axis(loc(qp.index), axis=1).to_string())
print("\n=== NEXT 12 h ===")
n = pd.DataFrame({"rawblend": blend["temp"], "corrected": qf["temp"]})
for m in C.MODELS: n[m] = fc[f"temp|{m}"]
for st in C.STATIONS: n[st] = per_f[st]["temp"]
n.index = loc(n.index); print(n.round(1).to_string())
print("\n=== last obs rows per station (UTC) ===")
for st in C.STATIONS:
    o = obs_raw[obs_raw["station"] == st].sort_values("time_utc").tail(3)[["time_utc", "temp", "wind", "gust"]]; print(st); print(o.to_string(index=False))
print("\nmodels at the time of last obs, hist (raw) per model:")
print(hist_raw.loc[past_idx[-3:], [f"temp|{m}" for m in C.MODELS]].round(1).to_string())

# ---------- backtest: does carrying the last few hours' error forward help? (all in-sample residuals, relative comparison)
import numpy as np
print("\n=== NOWCAST BACKTEST (last 30 d). MAE of corrected temp by lead hour; 'adj' = minus recent error * exp(-lead/tau) ===")
idx = hist.index[hist.index > now - pd.Timedelta(days=30)]
for st in C.STATIONS:
    o5 = obs[obs["station"] == st].drop_duplicates("time_utc").set_index("time_utc")["temp"]
    res = (o5 - cors[st].apply(hist.loc[idx])["temp"]).reindex(idx)
    rows = {}
    for tau in (None, 3, 6, 12):
        errs = {k: [] for k in (1, 2, 3, 6, 9, 12)}
        for T in idx[6:-12]:
            past = res.loc[T - pd.Timedelta(hours=3):T].dropna()
            if len(past) < 2:
                continue
            a = past.mean() if tau else 0.0
            for k in errs:
                r = res.get(T + pd.Timedelta(hours=k))
                if r is not None and not np.isnan(r):
                    errs[k].append(abs(r - a * (np.exp(-k / tau) if tau else 0)))
        rows["none" if tau is None else f"tau{tau}"] = {k: round(float(np.mean(v)), 2) if v else None for k, v in errs.items()}
    print(st, "last resid:", res.dropna().tail(3).round(1).tolist()); print(pd.DataFrame(rows).T.to_string())

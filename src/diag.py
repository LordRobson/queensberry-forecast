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

# ---------- backtest: weights fitted on days 60-30 ago, judged on the last 30 days (out of sample)
import numpy as np
from . import openmeteo as om
print("\n=== MODEL WEIGHT BACKTEST (weights from the older 30 d, scored on the newest 30 d) ===")
t_mid = now - pd.Timedelta(days=30)
w_old = om.model_weights(hist_raw, obs, t_mid, days=30)
w_now = om.model_weights(hist_raw, obs, now, days=30)
print("weights from older window:", w_old); print("weights from newest window:", w_now)
truth = obs[obs["time_utc"] > t_mid].groupby("time_utc")[["temp", "wind", "gust"]].mean()
eq, wt = om.blend(hist_raw), om.blend(hist_raw, w_old)
for v in ("temp", "wind", "gust"):
    rows = {}
    for m in C.MODELS:
        j = pd.concat([hist_raw[f"{v}|{m}"], truth[v]], axis=1, keys=["f", "o"]).dropna(); j = j[j.index > t_mid]
        rows[m] = (round((j.f - j.o).abs().mean(), 2), round((j.f - j.o).mean(), 2))
    for name, b in (("equal blend", eq), ("weighted blend", wt)):
        j = pd.concat([b[v], truth[v]], axis=1, keys=["f", "o"]).dropna(); j = j[j.index > t_mid]
        rows[name] = (round((j.f - j.o).abs().mean(), 2), round((j.f - j.o).mean(), 2))
    print(v, "(MAE, bias):", rows)

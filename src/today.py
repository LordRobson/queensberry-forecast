"""One-off: today's own-station readings against the forecasts issued for each hour."""
import pandas as pd
from . import ecowitt

start = pd.Timestamp("2026-12-26 11:00", tz="UTC")
o = ecowitt.hourly({"id": "ICROMW99"}, start)
print(o.tail(3).to_string()); print(o.columns.tolist())
o = o.copy()
tcol = "time_utc" if "time_utc" in o.columns else o.index.name
if tcol in o.columns:
    o = o.set_index(tcol)
o.index = pd.to_datetime(o.index, utc=True)
f = pd.read_csv("data/forecast_corr_log.csv", parse_dates=["issue_time", "valid_time"])
f = f[f.valid_time.isin(o.index)]
out = pd.DataFrame({"obs": o["temp"]})
for lead in (1, 6, 12, 24):
    for name, sel in (("own", f.station == "ICROMW99"), ("nbr", f.station != "ICROMW99")):
        s = f[sel & (f.lead_h == lead)].groupby("valid_time").temp.mean()
        out[f"{name}{lead}h"] = s
out.index = out.index.tz_convert("Pacific/Auckland").strftime("%a %H:%M")
print(out.round(1).to_string())
print("MAE vs obs:"); print((out.drop(columns="obs").sub(out.obs, axis=0)).abs().mean().round(2).to_string())
print("bias:"); print((out.drop(columns="obs").sub(out.obs, axis=0)).mean().round(2).to_string())

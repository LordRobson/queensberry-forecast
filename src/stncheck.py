"""One-off station review (prints to the Actions log only): how well each station's readings and corrected forecasts match the own station."""
import itertools
import numpy as np
import pandas as pd
from . import config as C, store
from .run import OBS_LOG, ingest_obs, to_property_height

pd.set_option("display.width", 220)
ingest_obs()
raw = store.read(OBS_LOG, ["time_utc"]); raw = raw[raw["station"].isin(C.STATIONS)]
obs = to_property_height(raw)
OWN = C.LIVE_STATION["id"]
o = obs[obs.station == OWN].drop_duplicates("time_utc").set_index("time_utc").sort_index()
start = o.index.min()
print(f"own station: {len(o)} hourly rows from {start}")

print("\n=== A. neighbour READINGS (temp/dew shifted to 500 m) vs own station, same hours ===")
rows = []
for st in C.STATIONS:
    if st == OWN: continue
    s = obs[obs.station == st].drop_duplicates("time_utc").set_index("time_utc").sort_index()
    j = s.join(o, lsuffix="_n", rsuffix="_o", how="inner")
    r = {"station": st, "n": len(j)}
    for v in ("temp", "wind", "gust"):
        d = (j[f"{v}_n"] - j[f"{v}_o"]).dropna()
        r[f"{v}_bias"] = d.mean(); r[f"{v}_mae"] = d.abs().mean(); r[f"{v}_corr"] = j[f"{v}_n"].corr(j[f"{v}_o"])
    wet_o = j["precip_o"] >= C.WET_MM; wet_n = j["precip_n"] >= C.WET_MM
    r["rain_mm_own"] = j["precip_o"].sum(); r["rain_mm_nbr"] = j["precip_n"].sum()
    r["wet_agree"] = (wet_o == wet_n).mean()
    rows.append(r)
print(pd.DataFrame(rows).round(2).to_string(index=False))

print("\n=== B. corrected FORECASTS vs own-station observations (valid hours since own station started) ===")
cl = store.read(C.DATA / "forecast_corr_log.csv", ["issue_time", "valid_time"])
cl = cl[(cl.valid_time > start) & cl.station.isin(C.STATIONS)]
for lo, hi, name in ((1, 12, "1-12h"), (13, 24, "13-24h"), (25, 48, "25-48h")):
    f = cl[(cl.lead_h >= lo) & (cl.lead_h <= hi)]
    p = {v: f.pivot_table(index=["issue_time", "valid_time"], columns="station", values=v) for v in ("temp", "wind", "gust")}
    idx = p["temp"].dropna().index
    ob = o.reindex(idx.get_level_values("valid_time"))
    print(f"-- {name}: {len(idx)} forecast/hour pairs with all four stations")
    sts = list(C.STATIONS)
    combos = {
        "current weights (own 2, nbrs 1/1/.5)": {s: C.STATIONS[s]["weight"] for s in sts},
        "equal": {s: 1.0 for s in sts},
        "neighbours only": {s: (0.0 if s == OWN else C.STATIONS[s]["weight"]) for s in sts},
        "own only": {s: (1.0 if s == OWN else 0.0) for s in sts},
        "own 4": {s: (4.0 if s == OWN else C.STATIONS[s]["weight"]) for s in sts},
        "own 1": {s: (1.0 if s == OWN else C.STATIONS[s]["weight"]) for s in sts},
    }
    res = []
    for cname, w in combos.items():
        r = {"weights": cname}
        for v in ("temp", "wind", "gust"):
            W = np.array([w[s] for s in p[v].columns], float)
            fc = (p[v].loc[idx].to_numpy() * W).sum(axis=1) / W.sum()
            e = fc - ob[v].to_numpy()
            r[f"{v}_mae"] = np.nanmean(np.abs(e)); r[f"{v}_bias"] = np.nanmean(e)
        res.append(r)
    for s in sts:
        r = {"weights": f"only {s}"}
        for v in ("temp", "wind", "gust"):
            e = p[v].loc[idx, s].to_numpy() - ob[v].to_numpy()
            r[f"{v}_mae"] = np.nanmean(np.abs(e)); r[f"{v}_bias"] = np.nanmean(e)
        res.append(r)
    print(pd.DataFrame(res).round(2).to_string(index=False))

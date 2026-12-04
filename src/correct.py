"""Local bias correction for one station.

 - temperature: ridge regression on the model residual (hour of day, sun angle, cloud, wind,
   a radiative-cooling index for clear calm nights, dewpoint depression) -> fixes frost-hollow lows
 - wind and gust: multiplicative ratios per 45-degree sector, split day/night (valley drainage vs foehn)
 - wind direction: circular offset per sector
 - rain: reliability calibration of 'share of models that say wet'
Every piece stays at identity until it has enough matched hours.
"""
import numpy as np
import pandas as pd

from . import config as C

SECTOR_NAMES = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def solar_elevation(idx, lat=None, lon=None):
    lat = C.LOCATION["lat"] if lat is None else lat
    lon = C.LOCATION["lon"] if lon is None else lon
    doy = np.asarray(idx.dayofyear)
    hrs = np.asarray(idx.hour) + np.asarray(idx.minute) / 60.0
    g = 2 * np.pi / 365 * (doy - 1 + (hrs - 12) / 24)
    decl = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g) - 0.006758 * np.cos(2 * g)
            + 0.000907 * np.sin(2 * g) - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g)
                    - 0.014615 * np.cos(2 * g) - 0.040849 * np.sin(2 * g))
    tst = hrs * 60 + eqt + 4 * lon
    ha = np.deg2rad(tst / 4 - 180)
    la = np.deg2rad(lat)
    sin_el = np.sin(la) * np.sin(decl) + np.cos(la) * np.cos(decl) * np.cos(ha)
    return np.degrees(np.arcsin(np.clip(sin_el, -1, 1)))


def ang_diff(a, b):
    return (np.asarray(a, float) - np.asarray(b, float) + 180) % 360 - 180


def sector(deg):
    d = np.nan_to_num(np.asarray(deg, dtype=float))
    return (((d + 22.5) % 360) // 45).astype(int) % 8


def _night(idx):
    return (solar_elevation(idx) < 0).astype(int)


def _tfeatures(d):
    lt = d.index.tz_convert(C.TZ)
    hr = np.asarray(lt.hour) + np.asarray(lt.minute) / 60.0
    ang = 2 * np.pi * hr / 24
    el = solar_elevation(d.index)
    cloud = d["cloud"].fillna(50).to_numpy() / 100.0
    wind = d["wind"].fillna(0).to_numpy()
    depr = np.minimum((d["temp"] - d["dew"]).fillna(5).to_numpy(), 15) / 10.0
    night = (el < 0).astype(float)
    cooling = night * (1 - cloud) * np.exp(-wind / 6.0)   # clear, calm night = strong radiative cooling
    return np.column_stack([
        np.sin(ang), np.cos(ang), np.sin(2 * ang), np.cos(2 * ang),
        np.clip(el, -10, 60) / 60.0, cloud, np.log1p(wind), cooling, depr, cooling * depr,
    ])


class Corrector:
    RIDGE = 0.05
    K_RATIO = 6.0     # pseudo-hours pulling each sector ratio towards 1
    K_DIR = 10.0
    M_RAIN = 8.0
    MAX_TEMP_ADJ = 8.0

    def __init__(self):
        self.p = {}
        self.n_train = 0

    # ------------------------------------------------------------------ fit
    def fit(self, tr):
        """tr: raw blend columns (temp, dew, cloud, wind, gust, wdir, p_rain_raw) + obs o_temp, o_wind, o_gust, o_wdir, o_precip."""
        self.p = {}
        self.n_train = int(tr[["temp", "o_temp"]].notna().all(axis=1).sum()) if len(tr) else 0
        if len(tr) == 0:
            return self
        self._fit_temp(tr)
        self._fit_wind(tr, "wind", "o_wind", "wind")
        self._fit_wind(tr, "gust", "o_gust", "gust")
        self._fit_dir(tr)
        self._fit_rain(tr)
        return self

    def _fit_temp(self, tr):
        d = tr[tr[["temp", "o_temp"]].notna().all(axis=1)]
        if len(d) < C.MIN_OBS_HOURS:
            return
        X = _tfeatures(d)
        y = (d["o_temp"] - d["temp"]).to_numpy()
        mu, sd = X.mean(0), X.std(0) + 1e-9
        Xs = (X - mu) / sd
        ym = y.mean()
        lam = self.RIDGE * len(d)
        w = np.linalg.solve(Xs.T @ Xs + lam * np.eye(Xs.shape[1]), Xs.T @ (y - ym))
        self.p["temp"] = {"mu": mu, "sd": sd, "w": w, "b": ym, "n": len(d)}

    def _fit_wind(self, tr, raw, obs, name):
        d = tr[tr[[raw, obs, "wdir"]].notna().all(axis=1)]
        if len(d) < C.MIN_OBS_HOURS:
            return
        grp = sector(d["wdir"]) * 2 + _night(d.index)
        m0 = max(float(d[raw].mean()), 1.0)
        ratio, counts = np.ones(16), np.zeros(16, int)
        for g in range(16):
            sel = grp == g
            counts[g] = int(sel.sum())
            if sel.any():
                r = (d[obs][sel].sum() + self.K_RATIO * m0) / (d[raw][sel].sum() + self.K_RATIO * m0)
                ratio[g] = float(np.clip(r, 0.3, 3.0))
        self.p[name] = {"ratio": ratio, "n": counts}

    def _fit_dir(self, tr):
        d = tr[tr[["wdir", "o_wdir", "wind", "o_wind"]].notna().all(axis=1)]
        d = d[(d["wind"] >= 8) & (d["o_wind"] >= 8)]
        if len(d) < C.MIN_OBS_HOURS // 2:
            return
        diff = np.deg2rad(ang_diff(d["o_wdir"], d["wdir"]))
        sec = sector(d["wdir"])
        off, cnt = np.zeros(8), np.zeros(8, int)
        for s in range(8):
            sel = sec == s
            cnt[s] = int(sel.sum())
            if sel.any():
                mean = np.degrees(np.arctan2(np.sin(diff[sel]).mean(), np.cos(diff[sel]).mean()))
                off[s] = np.clip(mean * cnt[s] / (cnt[s] + self.K_DIR), -45, 45)
        self.p["dir"] = {"offset": off, "n": cnt}

    def _fit_rain(self, tr):
        d = tr[tr[["p_rain_raw", "o_precip"]].notna().all(axis=1)]
        if len(d) < C.MIN_OBS_HOURS:
            return
        nm = len(C.MODELS)
        k = np.rint(d["p_rain_raw"].to_numpy() * nm).astype(int)
        wet = (d["o_precip"].to_numpy() >= C.WET_MM).astype(float)
        table = np.zeros(nm + 1)
        counts = np.zeros(nm + 1, int)
        for b in range(nm + 1):
            sel = k == b
            counts[b] = int(sel.sum())
            prior = float(np.clip(b / nm, 0.03, 0.95))
            table[b] = (wet[sel].sum() + self.M_RAIN * prior) / (counts[b] + self.M_RAIN)
        self.p["rain"] = {"table": table, "n": counts}

    # ---------------------------------------------------------------- apply
    def apply(self, d):
        """d: raw blend frame -> corrected temp, wind, gust, wdir, p_rain (same index)."""
        out = pd.DataFrame(index=d.index)
        out["temp"] = d["temp"]
        if "temp" in self.p and len(d):
            q = self.p["temp"]
            adj = ((_tfeatures(d) - q["mu"]) / q["sd"]) @ q["w"] + q["b"]
            out["temp"] = d["temp"] + np.clip(adj, -self.MAX_TEMP_ADJ, self.MAX_TEMP_ADJ)
        sec = sector(d["wdir"]) if len(d) else np.array([], int)
        grp = sec * 2 + (_night(d.index) if len(d) else np.array([], int))
        out["wind"] = d["wind"] * self.p["wind"]["ratio"][grp] if "wind" in self.p else d["wind"]
        out["gust"] = d["gust"] * self.p["gust"]["ratio"][grp] if "gust" in self.p else d["gust"]
        out["gust"] = np.maximum(out["gust"], out["wind"])
        out["wdir"] = (d["wdir"] + self.p["dir"]["offset"][sec]) % 360 if "dir" in self.p else d["wdir"]
        if "rain" in self.p and len(d):
            nm = len(C.MODELS)
            k = np.rint(d["p_rain_raw"].fillna(0).to_numpy() * nm).astype(int)
            out["p_rain"] = self.p["rain"]["table"][k]
        else:
            out["p_rain"] = d["p_rain_raw"]
        out["corrected"] = int(bool(self.p))
        return out

    # ----------------------------------------------------------- reporting
    def summary(self):
        s = {"n_train": self.n_train, "active": sorted(self.p)}
        if "wind" in self.p:
            s["wind_ratio_by_sector_day"] = {SECTOR_NAMES[i]: round(float(self.p["wind"]["ratio"][2 * i]), 2) for i in range(8)}
            s["wind_ratio_by_sector_night"] = {SECTOR_NAMES[i]: round(float(self.p["wind"]["ratio"][2 * i + 1]), 2) for i in range(8)}
        if "gust" in self.p:
            s["gust_ratio_by_sector_day"] = {SECTOR_NAMES[i]: round(float(self.p["gust"]["ratio"][2 * i]), 2) for i in range(8)}
            s["gust_ratio_by_sector_night"] = {SECTOR_NAMES[i]: round(float(self.p["gust"]["ratio"][2 * i + 1]), 2) for i in range(8)}
        if "temp" in self.p:
            s["temp_mean_adjustment"] = round(float(self.p["temp"]["b"]), 2)
        return s

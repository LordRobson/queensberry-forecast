"""A plain-language description of the next 48 hours, written from the hourly forecast.

Rule-based text, no model and no network. Everything it says is a number or a time taken straight from the forecast,
so it can never contradict the charts. Times are local (Pacific/Auckland).
"""
import math

import numpy as np
import pandas as pd

from . import config as C

FROM = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
ADJ = ["northerly", "north-easterly", "easterly", "south-easterly", "southerly", "south-westerly", "westerly", "north-westerly"]
COLS = ["temp", "temp_sd", "wind", "gust", "wdir", "cloud", "rain_mm", "p_rain", "frost"]


def _oct(deg):
    return int(((deg + 22.5) % 360) // 45) % 8


def _num(x, nd=0):
    v = round(float(x), nd)
    return 0 if v == 0 else (int(v) if nd == 0 else v)


def _hour(ts):
    h = ts.hour
    return "midnight" if h == 0 else "noon" if h == 12 else f"{h % 12}{'am' if h < 12 else 'pm'}"


def _strength(kmh):
    for limit, word in [(20, "light"), (29, "moderate"), (39, "fresh"), (50, "strong"), (62, "very strong")]:
        if kmh < limit:
            return word
    return "gale-force"


def _mean_dir(deg, w):
    deg, w = np.asarray(deg, float), np.asarray(w, float)
    ok = ~np.isnan(deg) & ~np.isnan(w)
    if not ok.any() or w[ok].sum() <= 0:
        return None
    r = np.deg2rad(deg[ok])
    return (math.degrees(math.atan2((np.sin(r) * w[ok]).sum(), (np.cos(r) * w[ok]).sum())) + 360) % 360


def _angdiff(a, b):
    return abs((a - b + 180) % 360 - 180)


def _frame(hourly):
    df = pd.DataFrame(hourly)
    if df.empty or "t" not in df:
        return pd.DataFrame()
    df["ts"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(C.TZ)
    for c in COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    df["date"] = df["ts"].dt.date
    return df.sort_values("ts").reset_index(drop=True)


def _rain_windows(g):
    wet = ((g["p_rain"] >= 0.5) | ((g["rain_mm"] >= 0.5) & (g["p_rain"] >= 0.35))).fillna(False).to_numpy()
    out = []
    for i in np.flatnonzero(wet):
        if out and i - out[-1][1] <= 2:          # bridge a single dry hour
            out[-1][1] = int(i)
        else:
            out.append([int(i), int(i)])
    return out


def _span(g, a, b):
    ta, tb = g["ts"].iloc[a], g["ts"].iloc[b]
    return f"{_hour(ta)}" if a == b else f"{_hour(ta)} to {_hour(tb)}"


def _rain_text(g):
    wins = _rain_windows(g)
    if not wins:
        pmax = g["p_rain"].max()
        if pd.notna(pmax) and pmax >= 0.3:
            i = int(g["p_rain"].idxmax())
            return f"A slight chance of a shower (up to {_num(pmax * 100)}%) around {_hour(g.loc[i, 'ts'])}."
        return "Dry."
    parts = []
    for a, b in wins:
        w = g.iloc[a:b + 1]
        mm = float(w["rain_mm"].sum(skipna=True))
        peak = float(w["rain_mm"].max(skipna=True)) if w["rain_mm"].notna().any() else 0.0
        amount = "under 1 mm" if mm < 1 else f"about {_num(mm)} mm"
        if peak >= 4:
            amount = "heavy at times, " + amount
        parts.append(f"{_span(g, a, b)} ({amount})")
    lead = "Rain likely" if len(parts) == 1 else "Rain likely in two or more spells"
    return f"{lead}: " + ("; ".join(parts) if len(parts) > 1 else parts[0]) + "."


def _sky_text(g):
    c = g["cloud"].dropna()
    if c.empty:
        return ""
    m = c.mean()
    sky = "Clear skies" if m < 20 else "Partly cloudy" if m < 45 else "Mostly cloudy" if m < 75 else "Overcast"
    h = len(c) // 2
    if len(c) >= 6:
        change = c.iloc[h:].mean() - c.iloc[:h].mean()
        if change <= -30:
            sky += ", clearing later"
        elif change >= 30:
            sky += ", cloud building later"
    return sky + "."


def _temp_text(g):
    t = g["temp"].dropna()
    if t.empty:
        return ""
    lo_i, hi_i = int(t.idxmin()), int(t.idxmax())
    lo, hi = _num(t.min()), _num(t.max())
    if t.max() - t.min() < 1.5:
        return f"Steady near {lo}°."
    lo_t, hi_t = _hour(g.loc[lo_i, "ts"]), _hour(g.loc[hi_i, "ts"])
    if lo_i < hi_i:
        return f"Warming from a low of {lo}° at {lo_t} to a high of {hi}° at {hi_t}."
    return f"Cooling from a high of {hi}° at {hi_t} to a low of {lo}° at {lo_t}."


def _wind_text(g):
    w = g["wind"].dropna()
    if w.empty:
        return ""
    mean = float(w.mean())
    if mean < 6:
        text = "Winds near calm."
    else:
        d = _mean_dir(g["wdir"], g["wind"])
        lo, hi = int(5 * round(np.percentile(w, 10) / 5)), int(5 * round(np.percentile(w, 90) / 5))
        rng = f"{lo} to {hi} km/h" if lo != hi else f"around {hi} km/h"
        text = f"{_strength(mean).capitalize()} {ADJ[_oct(d)] if d is not None else ''} winds of {rng}".replace("  ", " ")
        n = len(g)
        if d is not None and n >= 6:
            a = _mean_dir(g["wdir"].iloc[: n // 3], g["wind"].iloc[: n // 3])
            b = _mean_dir(g["wdir"].iloc[-(n // 3):], g["wind"].iloc[-(n // 3):])
            if a is not None and b is not None and _angdiff(a, b) >= 60 and _oct(a) != _oct(b):
                text += f", shifting from the {FROM[_oct(a)]} to the {FROM[_oct(b)]}"
        text += "."
    gu = g["gust"].dropna()
    if not gu.empty and gu.max() >= max(35.0, 1.4 * mean):
        i = int(gu.idxmax())
        text += f" Gusts to {_num(gu.max())} km/h around {_hour(g.loc[i, 'ts'])}."
    return text


def _frost_text(g):
    f2 = g.index[g["frost"] == 2].tolist()
    f1 = g.index[(g["frost"] == 1)].tolist()
    if f2:
        return f"Frost likely ({_hour(g.loc[f2[0], 'ts'])} to {_hour(g.loc[f2[-1], 'ts'])}), with air at or below 0°."
    if f1:
        return f"Ground frost possible ({_hour(g.loc[f1[0], 'ts'])} to {_hour(g.loc[f1[-1], 'ts'])})."
    return ""


def _titles(dates, df):
    out = []
    for k, d in enumerate(dates):
        g = df[df["date"] == d]
        wd, short = g["ts"].iloc[0].strftime("%A"), g["ts"].iloc[0].strftime("%a")
        if k == 0:
            title = f"Tonight ({short})" if g["ts"].iloc[0].hour >= 17 else f"Rest of today ({short})"
        elif k == 1:
            title = f"Tomorrow ({short})"
        else:
            title = wd
        if k > 0 and g["ts"].iloc[-1].hour < 21 and len(g) < 20:
            title += f", until {_hour(g['ts'].iloc[-1])}"
        out.append(title)
    return out


def _headline(df):
    parts = []
    t = df["temp"].dropna()
    if not t.empty:
        parts.append(f"temperatures from {_num(t.min())}° to {_num(t.max())}°")
    wins = _rain_windows(df)
    if wins:
        a, b = wins[0]
        total = float(sum(df.iloc[x:y + 1]["rain_mm"].sum(skipna=True) for x, y in wins))
        when = df["ts"].iloc[a]
        amt = "a little rain" if total < 1 else f"about {_num(total)} mm of rain"
        parts.append(f"{amt}, first around {when.strftime('%a')} {_hour(when)}")
    else:
        parts.append("no significant rain expected")
    gu = df["gust"].dropna()
    if not gu.empty and gu.max() >= 40:
        i = int(gu.idxmax())
        parts.append(f"gusts to {_num(gu.max())} km/h on {df.loc[i, 'ts'].strftime('%a')} {_hour(df.loc[i, 'ts'])}")
    f2 = df.index[df["frost"] == 2].tolist()
    f1 = df.index[df["frost"] == 1].tolist()
    if f2:
        parts.append(f"frost likely on {df.loc[f2[0], 'ts'].strftime('%a')} night")
    elif f1:
        parts.append(f"ground frost possible on {df.loc[f1[0], 'ts'].strftime('%a')} night")
    text = "; ".join(parts)
    return text[:1].upper() + text[1:] + "."


def _agreement(df):
    sd = df["temp_sd"].dropna()
    if sd.empty:
        return ""
    m = float(sd.mean())
    if m < 1.0:
        return "The weather models agree closely on temperatures."
    if m < 2.0:
        return f"The models differ moderately on temperatures (about ±{_num(m, 1)}°)."
    return f"The models disagree noticeably on temperatures (about ±{_num(m, 1)}°), so treat the detail with caution."


def build(hourly, corrected=False):
    """hourly: list of dicts as published in latest.json. Returns {} when there is nothing to describe."""
    df = _frame(hourly)
    if df.empty:
        return {}
    dates = list(dict.fromkeys(df["date"]))
    titles = _titles(dates, df)
    sections = []
    for d, title in zip(dates, titles):
        g = df[df["date"] == d].reset_index(drop=True)
        bits = [_sky_text(g), _temp_text(g), _wind_text(g), _rain_text(g), _frost_text(g)]
        sections.append({"title": title, "text": " ".join(b for b in bits if b)})
    basis = ("Adjusted using local station observations." if corrected else
             "Based on the average of ECMWF, ICON and GFS, not yet adjusted for your valley's local effects.")
    return {"headline": _headline(df), "sections": sections, "note": " ".join(x for x in [_agreement(df), basis] if x)}

"""Narrative text from synthetic hourly forecasts. No network."""
import pandas as pd

from src import narrative


def hours(start="2026-12-06T04:00:00Z", n=48, **f):
    idx = pd.date_range(start, periods=n, freq="h")
    out = []
    for i, t in enumerate(idx):
        row = dict(temp=10.0, temp_sd=0.5, wind=8.0, gust=12.0, wdir=270.0, cloud=10.0, rain_mm=0.0, p_rain=0.0, frost=0)
        for k, v in f.items():
            row[k] = v(i) if callable(v) else v
        row["t"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
        out.append(row)
    return out


def test_empty():
    assert narrative.build([]) == {}


def test_dry_calm_clear():
    n = narrative.build(hours(wind=2.0, gust=3.0))
    assert "no significant rain" in n["headline"]
    assert all("Dry." in s["text"] for s in n["sections"])
    assert all("near calm" in s["text"] for s in n["sections"])
    assert "not yet adjusted" in n["note"]


def test_rain_gust_frost():
    n = narrative.build(hours(
        rain_mm=lambda i: 2.0 if 20 <= i < 24 else 0.0, p_rain=lambda i: 0.9 if 20 <= i < 24 else 0.0,
        gust=lambda i: 70.0 if i == 30 else 12.0, wind=lambda i: 30.0 if i == 30 else 8.0,
        temp=lambda i: -1.0 if i == 6 else 8.0, frost=lambda i: 2 if i == 6 else 0), corrected=True)
    h = n["headline"]
    assert "mm of rain" in h and "gusts to 70 km/h" in h and "frost likely" in h
    assert "Rain likely" in " ".join(s["text"] for s in n["sections"])
    assert "Adjusted using local" in n["note"]


def test_missing_values_do_not_crash():
    n = narrative.build(hours(temp=None, wind=None, gust=None, wdir=None, cloud=None, rain_mm=None, p_rain=None, temp_sd=None))
    assert n["sections"]

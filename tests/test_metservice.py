"""MetService adapter on synthetic 1-minute data. No network."""
import numpy as np
import pandas as pd

from src import metservice as M


def rows(start="2026-12-14T00:00:00Z", minutes=300, **f):
    idx = pd.date_range(start, periods=minutes, freq="min")
    out = []
    for i, t in enumerate(idx):
        r = {"observation_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "air_temperature_1min_mean": 10.0 + i / 60,
             "dew_point_temperature_1min_mean": 5.0, "relative_humidity_1min_mean": 70.0, "wind_speed_1min_mean": 10.0,
             "wind_gust_speed_1min_max": 15.0 + (5 if i == 100 else 0), "wind_from_direction_1min_mean": 350.0 if i % 2 else 10.0,
             "rainfall_1min_sum": 0.1}
        r.update({k: (v(i) if callable(v) else v) for k, v in f.items()})
        out.append(r)
    return out[::-1]          # the API returns newest first


def test_units_and_hour_alignment():
    h = M.to_hourly(rows())
    assert h.index.name == "time_utc" and h.index.is_monotonic_increasing
    assert abs(h.loc["2026-12-14 02:00", "wind"] - 10 * 1.852) < 1e-6          # knots -> km/h
    assert abs(h.loc["2026-12-14 02:00", "temp"] - 12.0) < 0.02                 # mean of 01:30-02:29
    assert abs(h.loc["2026-12-14 02:00", "precip"] - 6.0) < 1e-6                # 60 minutes of 0.1 mm, hour ending 02:00
    assert abs(h.loc["2026-12-14 02:00", "gust"] - (15 + 5) * 1.852) < 1e-6    # gust spike at 01:40 is in the 02:00 window
    assert h["wdir"].between(0, 360).all()


def test_wind_direction_is_circular():
    h = M.to_hourly(rows())
    d = h.loc["2026-12-14 02:00", "wdir"]
    assert d < 1 or d > 359                                                      # 350 and 10 average to north, not 180


def test_drops_partial_hours_and_nulls():
    r = rows(minutes=95)                                                          # ends 01:34, so the 02:00 hour is incomplete
    h = M.to_hourly(r)
    assert h.index.max() <= pd.Timestamp("2026-12-14 01:00", tz="UTC")
    n = M.to_hourly(rows(air_temperature_1min_mean=None, wind_speed_1min_mean=None))
    assert len(n) == 0 or n["temp"].isna().all()


def test_empty():
    assert len(M.to_hourly([])) == 0

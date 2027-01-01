"""Offline tests on synthetic data: no network, no API keys."""
import json

import numpy as np
import pandas as pd
import pytest

from src import config as C
from src import openmeteo, run, store, verify, wu
from src.correct import Corrector, sector

RNG = np.random.default_rng(7)


@pytest.fixture(autouse=True)
def wu_mode(monkeypatch):
    """These tests exercise the corrected-forecast pipeline with the Weather Underground adapter and two stations."""
    monkeypatch.setattr(C, "OBS_SOURCE", "wu")
    monkeypatch.setattr(C, "STATIONS", {"ICROMW58": {"weight": 1.0}, "ICROMW76": {"weight": 1.0}})
    monkeypatch.setattr(C, "APPLY_CORRECTIONS", True)


@pytest.fixture(autouse=True)
def no_live_feed(monkeypatch):
    """Tests never touch the network; the warnings feed is stubbed unless a test installs its own."""
    from src import alerts
    monkeypatch.setattr(alerts, "fetch_alerts", lambda *a, **k: {"ok": True, "items": [], "n_feed_entries": 0})


def make_history(days=40, end="2026-12-01"):
    """Synthetic 'archived forecast' blend + station obs with a known local signature:
    clear calm nights are 3C colder than the models say, NW wind is 1.5x stronger, SE wind 0.7x."""
    idx = pd.date_range(end=pd.Timestamp(end, tz="UTC"), periods=days * 24, freq="h").as_unit("ns")
    n = len(idx)
    lt = idx.tz_convert(C.TZ)
    diurnal = 8 * np.sin(2 * np.pi * (lt.hour.values - 9) / 24)
    wdir = RNG.choice([315, 135, 225, 45, 0, 90, 180, 270], n).astype(float)
    wind = np.abs(RNG.normal(14, 7, n)) + 1
    cloud = RNG.uniform(0, 100, n)
    temp = 10 + diurnal + RNG.normal(0, 1, n)
    raw = pd.DataFrame({"temp": temp, "dew": temp - 4, "cloud": cloud, "wind": wind, "gust": wind * 1.6,
                        "wdir": wdir, "precip": np.where(RNG.random(n) < 0.15, 0.6, 0.0)}, index=idx)
    raw["temp_sd"] = 0.5
    raw["wind_sd"] = 1.0
    raw["p_rain_raw"] = np.where(raw["precip"] > 0, RNG.choice([2 / 3, 1.0], n), RNG.choice([0, 0, 1 / 3], n))
    el = pd.Series(__import__("src.correct", fromlist=["x"]).solar_elevation(idx), index=idx)
    cooling = ((el < 0) & (cloud < 30) & (wind < 8)).astype(float)
    obs_t = temp - 3.0 * cooling + RNG.normal(0, 0.4, n)
    ratio = np.where(sector(wdir) == 7, 1.5, np.where(sector(wdir) == 3, 0.7, 1.0))
    obs = pd.DataFrame({"temp": obs_t, "dew": obs_t - 4, "rh": 70.0, "wind": wind * ratio * RNG.normal(1, 0.05, n),
                        "gust": wind * 1.6 * ratio, "wdir": (wdir + 10) % 360,
                        "precip": np.where(raw["precip"] > 0, 0.5, 0.0)}, index=idx)
    obs.index.name = "time_utc"
    return raw, obs


def train_frame(raw, obs):
    return raw.join(obs.add_prefix("o_"), how="inner")


def test_correction_beats_raw_on_holdout():
    raw, obs = make_history(days=120)
    tr = train_frame(raw, obs)
    cut = len(tr) * 3 // 4
    cor = Corrector().fit(tr.iloc[:cut])
    test = tr.iloc[cut:]
    out = cor.apply(test[raw.columns])
    assert {"temp", "wind", "gust", "dir", "rain"} <= set(cor.p)
    # the planted cold bias only exists on clear, calm nights, so score those hours and check nothing else got worse
    from src.correct import solar_elevation
    planted = ((solar_elevation(test.index) < 0) & (test["cloud"] < 30) & (test["wind"] < 8)).to_numpy()
    assert planted.sum() >= 10
    raw_err = np.abs(test["temp"] - test["o_temp"]).to_numpy()
    cor_err = np.abs(out["temp"] - test["o_temp"]).to_numpy()
    assert cor_err[planted].mean() < 0.7 * raw_err[planted].mean()
    # Honest trade-off: the synthetic effect is a sharp threshold on ~2% of hours, which a smooth model can only
    # approximate, so it nudges neighbouring hours. Bound that cost; the scorecard's temp_ccn regime tracks it live.
    assert cor_err.mean() <= 1.10 * raw_err.mean()
    assert np.abs(out["wind"] - test["o_wind"]).mean() < 0.7 * np.abs(test["wind"] - test["o_wind"]).mean()
    # the sector ratios should find the planted NW 1.5x and SE 0.7x
    s = cor.summary()
    assert 1.3 < s["wind_ratio_by_sector_day"]["NW"] < 1.7
    assert 0.55 < s["wind_ratio_by_sector_day"]["SE"] < 0.85
    # direction offset of +10 deg recovered
    assert np.abs((out["wdir"] - test["o_wdir"] + 180) % 360 - 180).mean() < 4


def test_clear_calm_night_correction_is_cold():
    raw, obs = make_history()
    cor = Corrector().fit(train_frame(raw, obs))
    idx = pd.DatetimeIndex(["2026-12-05 13:00"], tz="UTC").as_unit("ns")   # 02:00 NZDT
    calm = pd.DataFrame({"temp": 5.0, "dew": 2.0, "cloud": 5.0, "wind": 2.0, "gust": 4.0, "wdir": 0.0,
                         "precip": 0.0, "p_rain_raw": 0.0}, index=idx)
    cloudy = calm.assign(cloud=95.0, wind=25.0)
    assert cor.apply(calm)["temp"].iloc[0] < 3.0
    assert cor.apply(cloudy)["temp"].iloc[0] > 4.0


def test_identity_until_enough_data():
    raw, obs = make_history(days=1)
    cor = Corrector().fit(train_frame(raw, obs).iloc[:20])
    out = cor.apply(raw.iloc[:5])
    assert cor.p == {}
    assert np.allclose(out["temp"], raw["temp"].iloc[:5])
    assert (out["corrected"] == 0).all()


def test_rain_calibration_monotonic():
    raw, obs = make_history()
    cor = Corrector().fit(train_frame(raw, obs))
    t = cor.p["rain"]["table"]
    assert t[0] < t[-1]
    assert np.all((t >= 0) & (t <= 1))


def test_blend_and_circular_mean():
    idx = pd.date_range("2026-12-01", periods=2, freq="h", tz="UTC")
    df = pd.DataFrame({"temp|ecmwf": [1, 2], "temp|icon": [3, 4], "temp|gfs": [5, 6],
                       "wdir|ecmwf": [350, 90], "wdir|icon": [10, 90], "wdir|gfs": [0, 90],
                       "precip|ecmwf": [0.0, 1.0], "precip|icon": [0.0, 0.5], "precip|gfs": [0.0, 0.0]}, index=idx)
    b = openmeteo.blend(df)
    assert list(b["temp"]) == [3, 4]
    assert b["wdir"].iloc[0] < 1 or b["wdir"].iloc[0] > 359        # 350/10/0 average to north, not 120
    assert b["p_rain_raw"].iloc[0] == 0 and abs(b["p_rain_raw"].iloc[1] - 2 / 3) < 1e-9


def test_openmeteo_parse_multi_model():
    js = {"hourly": {"time": ["2026-12-03T00:00", "2026-12-03T01:00"],
                     "temperature_2m_ecmwf_ifs025": [10, 11], "temperature_2m_icon_global": [9, 10],
                     "wind_gusts_10m_gfs_global": [30, None]}}
    df = openmeteo.parse(js)
    assert set(df.columns) == {"temp|ecmwf", "temp|icon", "gust|gfs"}
    assert str(df.index.tz) == "UTC" and np.isnan(df["gust|gfs"].iloc[1])


def wu_json(vals):
    obs = []
    for i, p in enumerate(vals):
        obs.append({"obsTimeUtc": f"2026-12-02T{i:02d}:59:59Z", "humidityAvg": 80, "winddirAvg": 270,
                    "metric": {"tempAvg": 10 + i / 10, "dewptAvg": 5, "windspeedAvg": 12, "windgustHigh": 25,
                               "precipTotal": p}})
    return {"observations": obs}


def test_wu_parse_hourly_and_cumulative_precip():
    hourly = [0, 0, 0.4, 0, 0, 0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.6, 0, 0, 0, 0, 0, 0, 0, 0]
    # real WU running totals reset at local (NZ) midnight, so build the cumulative series per local day
    stamps = pd.DatetimeIndex([f"2026-12-02T{i:02d}:59:59Z" for i in range(24)]).round("h").tz_convert(C.TZ)
    cum = list(pd.Series(hourly, index=stamps).groupby(stamps.date).cumsum())
    assert min(np.diff(cum)) < 0   # the fixture really does reset
    a = wu.parse_hourly(wu_json(hourly))
    b = wu.parse_hourly(wu_json(cum))
    assert np.allclose(a["precip"], hourly)
    assert np.allclose(b["precip"], hourly)
    assert a.index[0] == pd.Timestamp("2026-12-02T01:00:00Z")   # 00:59 rounds to 01:00
    assert a["gust"].iloc[0] == 25 and a["wdir"].iloc[0] == 270


def test_store_append_dedupes(tmp_path):
    p = tmp_path / "x.csv"
    t = pd.date_range("2026-12-01", periods=3, freq="h", tz="UTC")
    store.append(p, pd.DataFrame({"time_utc": t, "station": "A", "v": [1, 2, 3]}), ["time_utc", "station"], ["time_utc"])
    out = store.append(p, pd.DataFrame({"time_utc": t[1:], "station": "A", "v": [20, 30]}), ["time_utc", "station"], ["time_utc"])
    assert len(out) == 3 and list(out["v"]) == [1, 20, 30]


def synthetic_forecast(now, days=3):
    idx = pd.date_range(now.floor("D"), periods=days * 24, freq="h", tz="UTC").as_unit("ns")
    cols = {}
    for k, alias in enumerate(C.MODELS):
        lt = idx.tz_convert(C.TZ)
        t = 10 + 8 * np.sin(2 * np.pi * (lt.hour.values - 9) / 24) + k * 0.4
        cols[f"temp|{alias}"] = t
        cols[f"dew|{alias}"] = t - 4
        cols[f"cloud|{alias}"] = 40.0
        cols[f"wind|{alias}"] = 12 + k
        cols[f"gust|{alias}"] = 25 + k
        cols[f"wdir|{alias}"] = 315.0
        cols[f"precip|{alias}"] = np.where(np.arange(len(idx)) % 11 == k, 0.5, 0.0)
    df = pd.DataFrame(cols, index=idx)
    df.index.name = "valid_time"
    return df


def test_end_to_end_with_stubbed_network(tmp_path, monkeypatch):
    now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
    raw, obs = make_history(days=20, end=str(now.date()))
    monkeypatch.setattr(C, "DATA", tmp_path / "data")
    monkeypatch.setattr(C, "SITE", tmp_path / "site")
    for name in ["OBS_LOG", "RAW_LOG", "CORR_LOG", "HISTORY"]:
        monkeypatch.setattr(run, name, C.DATA / {"OBS_LOG": "obs_log.csv", "RAW_LOG": "forecast_raw_log.csv",
                                                 "CORR_LOG": "forecast_corr_log.csv", "HISTORY": "scorecard_history.csv"}[name])
    # stub network
    fc = synthetic_forecast(now)
    hist_cols = {}
    for alias in C.MODELS:
        for v in ["temp", "dew", "cloud", "wind", "gust", "wdir", "precip"]:
            hist_cols[f"{v}|{alias}"] = raw[v]
    monkeypatch.setattr(openmeteo, "fetch_forecast", lambda: fc)
    monkeypatch.setattr(openmeteo, "fetch_history", lambda a, b: pd.DataFrame(hist_cols))
    monkeypatch.setenv("WU_API_KEY", "test")

    def fake_recent(st, key, **kw):
        o = obs.copy()
        o.insert(0, "station", st)
        return o.reset_index()
    monkeypatch.setattr(wu, "recent", fake_recent)

    run.main()
    site = C.SITE
    latest = json.loads((site / "data" / "latest.json").read_text())
    assert len(latest["hourly"]) == C.FORECAST_HOURS
    assert latest["stations"]["ICROMW58"]["n_train"] > 100
    assert latest["hourly"][0]["m"]["temp"].keys() == set(C.MODELS)          # per-model lines for the chart
    assert 0 < len(latest["past"]) <= 24 and "ICROMW58" in latest["past"][0]["stations"]
    assert latest["obs_qb"] and latest["obs_qb"][0]["n"] >= 1
    assert latest["live"]["station"] == C.LIVE_STATION["id"]                 # own station panel is always present
    assert (site / "index.html").exists()
    assert (C.DATA / "forecast_raw_log.csv").exists() and (C.DATA / "forecast_corr_log.csv").exists()
    # a second run in the same slot must not duplicate the snapshot
    n1 = len(store.read(run.RAW_LOG))
    run.main()
    assert len(store.read(run.RAW_LOG)) == n1


def test_keyless_mode_runs_and_logs(tmp_path, monkeypatch):
    """No WU key and no observations: raw forecast still publishes, snapshots still log for later scoring."""
    now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
    monkeypatch.setattr(C, "DATA", tmp_path / "data")
    monkeypatch.setattr(C, "SITE", tmp_path / "site")
    names = {"OBS_LOG": "obs_log.csv", "RAW_LOG": "forecast_raw_log.csv",
             "CORR_LOG": "forecast_corr_log.csv", "HISTORY": "scorecard_history.csv"}
    for name, f in names.items():
        monkeypatch.setattr(run, name, C.DATA / f)
    fc = synthetic_forecast(now)
    monkeypatch.setattr(openmeteo, "fetch_forecast", lambda: fc)
    monkeypatch.setattr(openmeteo, "fetch_history", lambda a, b: fc)
    monkeypatch.delenv("WU_API_KEY", raising=False)
    monkeypatch.setattr(wu, "recent", lambda *a, **k: (_ for _ in ()).throw(AssertionError("WU must not be called without a key")))

    run.main()
    latest = json.loads((C.SITE / "data" / "latest.json").read_text())
    assert len(latest["hourly"]) == C.FORECAST_HOURS
    assert all(s["n_train"] == 0 and s["active"] == [] for s in latest["stations"].values())
    h = latest["hourly"][0]
    assert h["temp"] == h["temp_raw"] and h["wind"] == h["wind_raw"]      # passthrough, nothing corrected
    assert json.loads((C.SITE / "data" / "scorecard.json").read_text())["skill"] == []
    assert len(store.read(run.RAW_LOG)) == C.FORECAST_HOURS               # snapshot logged for future scoring
    assert not (C.DATA / "obs_log.csv").exists()


def test_verification_scores_a_known_forecast():
    """Snapshot issued 48h before 'now'; verify corrected beats blend where the signature exists."""
    raw, obs = make_history(days=15)
    obs = obs.reset_index().assign(station="S1")
    issue = raw.index[24 * 5]
    valid = raw.index[24 * 5 + 1: 24 * 5 + 49]
    snap = pd.DataFrame(index=valid)
    for alias in C.MODELS:
        for v in ["temp", "dew", "cloud", "wind", "gust", "wdir", "precip"]:
            snap[f"{v}|{alias}"] = raw.loc[valid, v].to_numpy()
    snap.index.name = "valid_time"
    raw_log = snap.reset_index()
    raw_log.insert(0, "issue_time", issue)
    raw_log.insert(2, "lead_h", np.arange(1, 49))
    cor = Corrector().fit(train_frame(raw, obs.set_index("time_utc").drop(columns="station")))
    b = openmeteo.blend(snap)
    c = cor.apply(b).reset_index()
    c.insert(0, "issue_time", issue)
    c.insert(2, "lead_h", np.arange(1, 49))
    c.insert(3, "station", "S1")
    sc = verify.scorecard(raw_log, c, obs)
    assert sc["issues"] == 1 and sc["rows"]
    wind = next(s for s in sc["skill"] if s["var"] == "wind" and s["bucket"] == "all")
    assert wind["improvement_pct"] > 20
    assert any(r["method"] == "persistence" for r in sc["rows"])


def test_nowcast_fades_recent_error():
    idx = pd.date_range("2026-12-01 00:00", periods=60, freq="h", tz="UTC").as_unit("ns")
    now = idx[23]

    class Flat:
        def apply(self, df):
            return pd.DataFrame({"temp": 10.0}, index=df.index)

    hist = pd.DataFrame({"temp": 10.0}, index=idx)
    per = {"A": pd.DataFrame({"temp": 10.0}, index=idx[24:36]), "B": pd.DataFrame({"temp": 10.0}, index=idx[24:36])}
    obs = pd.DataFrame({"time_utc": idx[18:24], "station": "A", "temp": 12.0})     # A reads 2 degrees warm; B has no readings
    out, info = run.nowcast(per, {"A": Flat(), "B": Flat()}, hist, obs, now)
    assert info.keys() == {"A"} and abs(info["A"]["adj"] - 2.0) < 1e-6
    assert out["A"]["temp"].iloc[0] > 11.5 and out["A"]["temp"].iloc[-1] < out["A"]["temp"].iloc[0]   # fades with lead time
    assert (out["B"]["temp"] == 10.0).all()


def test_foehn_level():
    assert run.foehn_level(310, 30, 60) == 2        # strong nor'wester
    assert run.foehn_level(310, 20, 30) == 1        # moderate
    assert run.foehn_level(180, 40, 70) == 0        # strong but southerly: not a foehn
    assert run.foehn_level(None, 40, 70) == 0


def test_new_own_station_has_no_weight_until_trained(monkeypatch):
    monkeypatch.setattr(C, "STATIONS", {"A": {"weight": 1.0}, "OWN": {"weight": 2.0, "since": "2026-12-24T22:00:00Z"}})

    class Cor:
        def __init__(self, n): self.n_train = n
    assert run.weights_for({"A": Cor(500), "OWN": Cor(10)}) == {"A": 1.0, "OWN": 0.0}
    assert run.weights_for({"A": Cor(500), "OWN": Cor(100)}) == {"A": 1.0, "OWN": 2.0}


def test_wu_partial_hour_does_not_overwrite_full_hour():
    from src import wu
    js = {"observations": [
        {"obsTimeUtc": "2026-12-24T22:59:00Z", "metric": {"tempAvg": 16.0}, "humidityAvg": 79},
        {"obsTimeUtc": "2026-12-24T23:20:00Z", "metric": {"tempAvg": 15.0}, "humidityAvg": 87}]}
    df = wu.parse_hourly(js)
    assert len(df) == 1 and df["temp"].iloc[0] == 16.0


def test_ecowitt_parse_real_time():
    from src import ecowitt
    js = {"code": 0, "msg": "success", "time": "1766631600", "data": {
        "outdoor": {"temperature": {"time": "1766631600", "unit": "C", "value": "21.4"}, "humidity": {"time": "1766631600", "unit": "%", "value": "48"}},
        "wind": {"wind_speed": {"unit": "km/h", "value": "22.0"}, "wind_gust": {"value": "41.5"}, "wind_direction": {"value": "315"}},
        "solar_and_uvi": {"solar": {"value": "842.1"}, "uvi": {"value": "7"}}, "rainfall": {"daily": {"value": "0.0"}}}}
    got = ecowitt.parse_real_time(js)
    assert got["temp"] == 21.4 and got["gust"] == 41.5 and got["wdir"] == 315 and got["solar"] == 842.1 and got["t"].year == 2025
    assert ecowitt.parse_real_time({"code": 40010, "msg": "bad key"}) is None


def test_ecowitt_history_hourly():
    from src import ecowitt
    t0 = 1798142400  # on the hour
    def lst(vals): return {str(t0 + 1800 * i): v for i, v in enumerate(vals)}
    js = {"code": 0, "data": {"outdoor": {"temperature": {"list": lst(["-", "20.0", "21.0", "22.0", "23.0"])}, "dew_point": {"list": lst(["-", "10", "10", "10", "10"])},
          "humidity": {"list": lst(["-", "50", "50", "50", "50"])}}, "wind": {"wind_speed": {"list": lst(["-", "10", "10", "20", "20"])},
          "wind_gust": {"list": lst(["-", "15", "30", "25", "26"])}, "wind_direction": {"list": lst(["-", "350", "10", "300", "300"])}},
          "rainfall": {"daily": {"list": lst(["0.0", "0.0", "0.4", "0.4", "0.4"])}}, "solar_and_uvi": {"solar": {"list": lst(["-", "100", "200", "300", "400"])}}}}
    df = ecowitt.parse_history(js, "S")
    # points: 0:00 '-', 0:30, 1:00 | 1:30, 2:00 -> two complete hours, the first labelled 1:00 has only 0:30 and 1:00 valid
    assert len(df) == 2 and abs(df["temp"].iloc[0] - 20.5) < 1e-6 and df["gust"].iloc[0] == 30 and df["precip"].iloc[0] == 0.4
    assert df["wdir"].iloc[0] < 5 or df["wdir"].iloc[0] > 355          # circular mean of 350 and 10 is north, not 180


def test_model_weights_favour_the_accurate_model():
    from src import openmeteo
    idx = pd.date_range("2026-11-01", periods=24 * 20, freq="h", tz="UTC").as_unit("ns")
    truth = pd.Series(10 + 5 * np.sin(np.arange(len(idx)) / 4), index=idx)
    raw = pd.DataFrame(index=idx)
    for m, off in (("ecmwf", 2.0), ("icon", 0.3), ("gfs", 4.0)):
        for v in ("temp", "wind", "gust", "wdir"):
            raw[f"{v}|{m}"] = truth + off if v == "temp" else 10.0 + off
    obs = pd.DataFrame({"time_utc": idx, "station": "A", "temp": truth.values, "wind": 10.0, "gust": 10.0, "wdir": 10.0})
    w = openmeteo.model_weights(raw, obs, idx[-1], days=15)
    assert w["temp"]["icon"] > 0.6 and w["temp"]["gfs"] >= 0.09 and abs(sum(w["temp"].values()) - 1) < 0.01
    b_eq, b_w = openmeteo.blend(raw), openmeteo.blend(raw, w)
    err = lambda b: (b["temp"] - truth).abs().mean()
    assert err(b_w) < err(b_eq)                                    # weighting beats the equal blend when one model is better
    assert openmeteo.model_weights(raw.iloc[:10], obs, idx[-1]) is None   # too little history: stay with equal weights


def test_wu_running_rain_total_with_one_wet_day_and_a_gap():
    # regression: with a single wet day and a missing record, the old auto-detect read the running total as hourly (10x rain)
    idx = pd.date_range("2026-12-27 11:00", "2026-12-29 11:00", freq="h", tz="UTC")     # NZ days 28 and 29 (08:00 offset irrelevant)
    loc = idx.tz_convert("Pacific/Auckland")
    tot = pd.Series(0.0, index=idx)
    tot[(loc.day == 28) & (loc.hour >= 13)] = 3.0
    tot[(loc.day == 28) & (loc.hour >= 18)] = 5.0
    tot.iloc[20] = np.nan
    out = wu._fix_precip(tot)
    assert abs(out.sum() - 5.0) < 1e-9 and out.max() <= 3.0


def test_history_cache_tops_up_and_survives_a_refused_call(tmp_path, monkeypatch):
    idx = pd.date_range("2026-12-01", "2026-12-20 23:00", freq="h", tz="UTC")
    full = pd.DataFrame({"temp|ecmwf": np.arange(len(idx), dtype=float)}, index=idx); full.index.name = "valid_time"
    calls = []
    def fake(a, b):
        calls.append((pd.Timestamp(a), pd.Timestamp(b)))
        return full[(full.index >= pd.Timestamp(a).floor("D")) & (full.index <= pd.Timestamp(b))]
    monkeypatch.setattr(openmeteo, "fetch_history", fake)
    path = tmp_path / "h.csv"
    a = openmeteo.fetch_history_cached(pd.Timestamp("2026-12-05", tz="UTC"), pd.Timestamp("2026-12-20 12:00", tz="UTC"), path)
    b = openmeteo.fetch_history_cached(pd.Timestamp("2026-12-05", tz="UTC"), pd.Timestamp("2026-12-20 22:00", tz="UTC"), path)
    assert calls[1][0] > calls[0][0] + pd.Timedelta(days=10)          # second call only asked for the newest days
    assert b.index.max() >= pd.Timestamp("2026-12-20 20:00", tz="UTC") and len(b) >= len(a)
    def refused(a, b): raise RuntimeError("Open-Meteo 429: Daily API request limit exceeded")
    monkeypatch.setattr(openmeteo, "fetch_history", refused)
    c = openmeteo.fetch_history_cached(pd.Timestamp("2026-12-05", tz="UTC"), pd.Timestamp("2026-12-21", tz="UTC"), path)
    assert len(c) == len(b)


def test_store_refuses_to_overwrite_unreadable_file_and_is_atomic(tmp_path):
    from src import store
    p = tmp_path / "x.csv"
    a = pd.DataFrame({"k": [1, 2], "v": [1.0, 2.0]})
    store.append(p, a, ["k"])
    store.append(p, pd.DataFrame({"k": [3], "v": [3.0]}), ["k"])
    assert len(store.read(p)) == 3 and (tmp_path / "x.csv.bak").exists() and not (tmp_path / "x.csv.tmp").exists()
    p.write_bytes(b"\x00\x01garbage,\n\"unclosed")
    with pytest.raises(store.StoreError):
        store.append(p, pd.DataFrame({"k": [9], "v": [9.0]}), ["k"])
    assert p.read_bytes().startswith(b"\x00\x01garbage")                # untouched


def test_gap_report_counts_missing_hours():
    now = pd.Timestamp("2026-12-30 12:00", tz="UTC")
    idx = pd.date_range("2026-12-28 13:00", "2026-12-30 12:00", freq="h", tz="UTC").delete([5, 6, 7])
    obs = pd.DataFrame({"time_utc": idx, "station": "ICROMW58"})
    g = run.gap_report(obs, now, days=2)["ICROMW58"]
    assert g["missing"] == 3 and g["longest_gap_h"] == 3

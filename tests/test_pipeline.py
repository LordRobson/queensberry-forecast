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
    monkeypatch.setattr(C, "PRIVATE_SITE", tmp_path / "private_site")
    monkeypatch.setattr(C, "PRIVATE_DATA", tmp_path / "private_data")
    for name in ["OBS_LOG", "RAW_LOG", "CORR_LOG", "HISTORY"]:
        monkeypatch.setattr(run, name, (C.PRIVATE_DATA if name in ("OBS_LOG", "CORR_LOG") else C.DATA) / {"OBS_LOG": "obs_log.csv", "RAW_LOG": "forecast_raw_log.csv",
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

    def fake_recent(st, key):
        o = obs.copy()
        o.insert(0, "station", st)
        return o.reset_index()
    monkeypatch.setattr(wu, "recent", fake_recent)

    run.main()
    site = C.SITE
    latest = json.loads((C.PRIVATE_SITE / "data" / "latest.json").read_text())
    assert len(latest["hourly"]) == C.FORECAST_HOURS
    assert latest["narrative"]["headline"]
    assert latest["stations"]["ICROMW58"]["n_train"] > 100
    assert (site / "index.html").exists()
    assert (C.DATA / "forecast_raw_log.csv").exists() and (C.PRIVATE_DATA / "forecast_corr_log.csv").exists()
    assert not (C.DATA / "forecast_corr_log.csv").exists()            # corrected forecasts never go in the public repo
    assert (C.PRIVATE_SITE / "index.html").exists()
    # MetService terms: nothing forecast-shaped on the public site
    pub = (site / "data" / "latest.json").read_text()
    assert "hourly" not in pub and "narrative" not in pub and "recent_obs" not in pub
    assert json.loads(pub)["stations"]["ICROMW58"]["n_train"] > 100
    assert 'name="robots" content="noindex' in (site / "index.html").read_text()
    assert "latest.json" in (site / "index.html").read_text() and "L.hourly" not in (site / "index.html").read_text()
    # a second run in the same slot must not duplicate the snapshot
    n1 = len(store.read(run.RAW_LOG))
    run.main()
    assert len(store.read(run.RAW_LOG)) == n1


def test_keyless_mode_runs_and_logs(tmp_path, monkeypatch):
    """No WU key and no observations: raw forecast still publishes, snapshots still log for later scoring."""
    now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
    monkeypatch.setattr(C, "DATA", tmp_path / "data")
    monkeypatch.setattr(C, "SITE", tmp_path / "site")
    monkeypatch.setattr(C, "PRIVATE_SITE", tmp_path / "private_site")
    monkeypatch.setattr(C, "PRIVATE_DATA", tmp_path / "private_data")
    names = {"OBS_LOG": "obs_log.csv", "RAW_LOG": "forecast_raw_log.csv",
             "CORR_LOG": "forecast_corr_log.csv", "HISTORY": "scorecard_history.csv"}
    for name, f in names.items():
        monkeypatch.setattr(run, name, (C.PRIVATE_DATA if name in ("OBS_LOG", "CORR_LOG") else C.DATA) / f)
    fc = synthetic_forecast(now)
    monkeypatch.setattr(openmeteo, "fetch_forecast", lambda: fc)
    monkeypatch.setattr(openmeteo, "fetch_history", lambda a, b: fc)
    monkeypatch.delenv("WU_API_KEY", raising=False)
    monkeypatch.setattr(wu, "recent", lambda *a, **k: (_ for _ in ()).throw(AssertionError("WU must not be called without a key")))

    run.main()
    latest = json.loads((C.PRIVATE_SITE / "data" / "latest.json").read_text())
    assert len(latest["hourly"]) == C.FORECAST_HOURS
    assert all(s["n_train"] == 0 and s["active"] == [] for s in latest["stations"].values())
    h = latest["hourly"][0]
    assert h["temp"] == h["temp_raw"] and h["wind"] == h["wind_raw"]      # passthrough, nothing corrected
    assert json.loads((C.SITE / "data" / "scorecard.json").read_text())["skill"] == []
    assert len(store.read(run.RAW_LOG)) == C.FORECAST_HOURS               # snapshot logged for future scoring
    assert not (C.PRIVATE_DATA / "obs_log.csv").exists()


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


def test_legacy_corrected_log_moves_out_of_git_folder(tmp_path, monkeypatch):
    """The old public data/forecast_corr_log.csv is moved into the private folder (history kept) and removed."""
    now = pd.Timestamp.now(tz="UTC").floor("h").as_unit("ns")
    monkeypatch.setattr(C, "DATA", tmp_path / "data")
    monkeypatch.setattr(C, "SITE", tmp_path / "site")
    monkeypatch.setattr(C, "PRIVATE_SITE", tmp_path / "private_site")
    monkeypatch.setattr(C, "PRIVATE_DATA", tmp_path / "private_data")
    for name, f in {"OBS_LOG": "obs_log.csv", "CORR_LOG": "forecast_corr_log.csv"}.items():
        monkeypatch.setattr(run, name, C.PRIVATE_DATA / f)
    monkeypatch.setattr(run, "RAW_LOG", C.DATA / "forecast_raw_log.csv")
    monkeypatch.setattr(run, "HISTORY", C.DATA / "scorecard_history.csv")
    monkeypatch.setattr(run, "LEGACY_CORR_LOG", C.DATA / "forecast_corr_log.csv")
    C.DATA.mkdir(parents=True)
    (C.DATA / "forecast_corr_log.csv").write_text("issue_time,valid_time,lead_h,station,temp,wind,gust,wdir,p_rain,corrected\n2026-12-01 00:00:00+00:00,2026-12-01 01:00:00+00:00,1,NZCLX,1.0,2.0,3.0,4.0,0.1,1\n")
    fc = synthetic_forecast(now)
    monkeypatch.setattr(openmeteo, "fetch_forecast", lambda: fc)
    monkeypatch.setattr(openmeteo, "fetch_history", lambda a, b: fc)
    monkeypatch.delenv("WU_API_KEY", raising=False)
    run.main()
    assert not (C.DATA / "forecast_corr_log.csv").exists()
    assert ",NZCLX,1.000,2.000" in (C.PRIVATE_DATA / "forecast_corr_log.csv").read_text()

"""Live check of every external dependency. Run this first (Actions -> smoke-test) after setting up.

    python -m src.smoke
It exits non-zero if something the pipeline needs is missing, and prints what it found either way.
"""
import math
import sys

import pandas as pd

from . import config as C
from . import openmeteo, wu


def km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def main():
    bad = []
    print("== Open-Meteo forecast ==")
    try:
        fc = openmeteo.fetch_forecast()
        print(f"{len(fc)} hourly rows, {fc.index[0]} to {fc.index[-1]}")
        for alias in C.MODELS:
            cols = [c for c in fc.columns if c.endswith("|" + alias)]
            share = fc[cols].notna().mean().mean() if cols else 0
            first48 = fc[cols].iloc[:48].notna().mean().mean() if cols else 0
            print(f"  {alias:6} {len(cols)}/{len(C.VARS)} variables, {share:.0%} filled over 72h, {first48:.0%} over first 48h")
            if not cols or first48 < 0.9:
                bad.append(f"model {alias} is missing or sparse")
    except Exception as e:
        bad.append(f"forecast fetch failed: {e}")
        print("  FAILED:", e)

    print("== Open-Meteo history (training source) ==")
    try:
        now = pd.Timestamp.now(tz="UTC")
        h = openmeteo.fetch_history(now - pd.Timedelta(days=10), now)
        print(f"{len(h)} rows; temp filled: " + ", ".join(f"{a} {h[f'temp|{a}'].notna().mean():.0%}" for a in C.MODELS if f"temp|{a}" in h))
    except Exception as e:
        bad.append(f"history fetch failed: {e}")
        print("  FAILED:", e)

    print("== Weather Underground ==")
    key = wu.key_from_env()
    if not key:
        print("  No WU_API_KEY set: running in raw-model mode (no local corrections or scorecard).")
        print("  That is fine. Forecasts are still logged so they can be scored once an observation source exists.")
    else:
        for st in C.STATIONS:
            try:
                js = wu.fetch_day(st, pd.Timestamp.now(tz=C.TZ).date(), key)
                obs = js.get("observations") or []
                if not obs:
                    bad.append(f"{st}: no observations returned today (offline station, or wrong ID)")
                    print(f"  {st}: NO DATA")
                    continue
                df = wu.parse_hourly(js)
                first = obs[0]
                lat, lon = first.get("lat"), first.get("lon")
                where = f"{km(C.LOCATION['lat'], C.LOCATION['lon'], lat, lon):.1f} km from the forecast point" if lat is not None and lon is not None else "location not in response"
                print(f"  {st}: {len(df)} hourly rows today, latest {df.index[-1]}, {where}")
                print("     last row:", df.iloc[-1].round(1).to_dict())
                print("     precipTotal raw values today:", [o.get("metric", {}).get("precipTotal") for o in obs][-12:])
                print("     keys in a record:", sorted(first.keys()))
                missing = [c for c in ["temp", "wind", "gust", "wdir"] if df[c].isna().all()]
                if missing:
                    bad.append(f"{st}: no values for {missing}")
            except Exception as e:
                bad.append(f"{st}: {e}")
                print(f"  {st}: FAILED: {e}")

    print("== MetService warnings feed (optional: failure here is a note, not a problem) ==")
    try:
        import requests
        from . import alerts
        r = requests.get(alerts.FEED_URL, headers={"User-Agent": alerts.UA}, timeout=30)
        print(f"  GET {alerts.FEED_URL} -> HTTP {r.status_code}, {r.headers.get('content-type')}, {len(r.text)} chars")
        print("  first 600 chars:", " ".join(r.text[:600].split()))
        res = alerts.fetch_alerts()
        print(f"  parsed: ok={res['ok']} feed_entries={res['n_feed_entries']} cap_documents={res['n_cap_fetched']} "
              f"matching_otago={len(res['items'])}" + (f" error={res['error']}" if res["error"] else ""))
        for it in res["items"][:5]:
            print(f"   - [{it['relevance']}] {it['title']} | areas: {'; '.join(it['areas']) or '-'} | expires {it['expires']}")
    except Exception as e:
        print(f"  could not check the feed: {type(e).__name__}: {e}")

    print()
    if bad:
        print("PROBLEMS:\n - " + "\n - ".join(bad))
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

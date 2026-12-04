"""One-off backfill of station observations so corrections work from the first run.

    python -m src.bootstrap --days 45
"""
import argparse
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from . import config as C
from . import store, wu
from .run import OBS_LOG


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=45)
    args = ap.parse_args()
    key = wu.key_from_env()
    if not key:
        raise SystemExit("Set WU_API_KEY first.")
    today = datetime.now(ZoneInfo(C.TZ)).date()
    for st in C.STATIONS:
        frames = []
        for n in range(args.days, -1, -1):
            day = today - timedelta(days=n)
            try:
                df = wu.parse_hourly(wu.fetch_day(st, day, key))
            except wu.WUError as e:
                print(f"{st} {day}: {e}")
                continue
            if len(df):
                df.insert(0, "station", st)
                frames.append(df.reset_index())
            time.sleep(0.3)
        if frames:
            store.append(OBS_LOG, pd.concat(frames), ["time_utc", "station"], ["time_utc"])
        print(f"{st}: backfilled {sum(len(f) for f in frames)} hourly rows")


if __name__ == "__main__":
    main()

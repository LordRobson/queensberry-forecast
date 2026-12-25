"""Lightweight job: fetch only the owner's station's newest reading and write live.json (published to the `live` branch by
live.yml). The dashboard polls it, so 'Right now' stays minutes old even when the hourly forecast job runs late."""
import json
import sys
import pandas as pd
from . import config as C, ecowitt, wu


def main(out="live.json"):
    cfg = C.LIVE_STATION
    cur = ecowitt.fetch_current()
    if cur is None and wu.key_from_env():
        cur = wu.fetch_current(cfg["id"], wu.key_from_env())
    since = C.STATIONS.get(cfg["id"], {}).get("since")
    if cur is None or cur.get("temp") is None or (since and cur["t"] <= pd.Timestamp(since)):
        print("no usable reading; leaving the published file as it is")
        return 1
    row = {"t": cur["t"].strftime("%Y-%m-%dT%H:%M:%SZ")}
    for k in ("temp", "rh", "wind", "gust", "wdir", "precip", "solar"):
        v = cur.get(k)
        row[k] = None if v is None or pd.isna(v) else round(float(v), 1)
    row["current"] = True
    json.dump({"generated_at": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), "station": cfg["id"], "elev": cfg.get("elev"), "current": row},
              open(out, "w"))
    print("wrote", out, row["t"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

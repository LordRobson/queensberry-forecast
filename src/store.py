"""Tiny CSV helpers: UTC-safe reads and de-duplicating appends."""
from pathlib import Path

import pandas as pd


def utc(x):
    """Parse to tz-aware UTC at ns resolution so frames from different sources join cleanly."""
    t = pd.to_datetime(x, utc=True)
    if isinstance(t, pd.DatetimeIndex):
        return t.as_unit("ns")
    if isinstance(t, pd.Series):
        return t.dt.as_unit("ns")
    return t


def read(path, time_cols=()):
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return pd.DataFrame()
    df = pd.read_csv(p)
    for c in time_cols:
        if c in df:
            df[c] = utc(df[c])
    return df


def append(path, new, keys, time_cols=()):
    """Append rows, drop duplicates on `keys` (newest wins), write, return the full frame."""
    old = read(path, time_cols)
    if new is None or len(new) == 0:
        return old
    new = new.copy()
    for c in time_cols:
        new[c] = utc(new[c])
    df = pd.concat([old, new], ignore_index=True) if len(old) else new
    df = df.drop_duplicates(subset=keys, keep="last").sort_values(keys).reset_index(drop=True)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, float_format="%.3f")
    return df

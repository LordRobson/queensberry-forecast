"""Tiny CSV helpers: UTC-safe reads and de-duplicating appends."""
import os
import shutil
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


class StoreError(RuntimeError):
    pass


def read(path, time_cols=()):
    """A missing or empty file is an empty frame. A file that exists but cannot be read raises, so a bad read can never
    be mistaken for 'no data yet' and then overwritten by the next append."""
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return pd.DataFrame()
    try:
        df = pd.read_csv(p)
    except Exception as e:
        raise StoreError(f"{p.name} exists but could not be read ({e}); not overwriting it") from e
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
    if len(old) and len(df) < len(old):
        raise StoreError(f"{Path(path).name}: refusing to write {len(df)} rows over {len(old)} existing rows")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    df.to_csv(tmp, index=False, float_format="%.3f")
    if path.exists() and path.stat().st_size:
        shutil.copy2(path, path.with_name(path.name + ".bak"))      # last good copy
    os.replace(tmp, path)                                            # atomic: a crash leaves the old file intact
    return df

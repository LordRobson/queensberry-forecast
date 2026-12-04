"""MetService severe weather warnings and watches, via the public CAP RSS feed, filtered to the Queensberry area.

Never raises: any failure becomes {"ok": False, "error": ...} so a feed outage cannot break the forecast run.
The feed layout was not verifiable when this was written, so parsing is deliberately tolerant:
it accepts RSS or Atom, and CAP 1.x alerts either linked from entries or served directly.
"""
import re
import time
import unicodedata
from datetime import datetime, timezone
import xml.etree.ElementTree as ET

import requests

FEED_URL = "https://alerts.metservice.com/cap/rss"
PAGE_URL = "https://www.metservice.com/warnings/home"
UA = "queensberry-forecast/1.0 (personal, non-commercial; github.com/LordRobson/queensberry-forecast)"

# Area wording that means "this is about my valley" vs "somewhere in the wider region".
LOCAL = ["central otago", "queenstown", "wanaka", "southern lakes", "lakes and headwaters", "otago lakes",
         "otago headwaters", "cromwell", "lindis", "lakes district"]
REGION = ["otago"]

MAX_ENTRIES = 40
BUDGET_S = 40      # hard cap on total time spent following alert links, so a slow feed can never stall the hourly run


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _text(el, name):
    for c in _children(el, name):
        if c.text and c.text.strip():
            return c.text.strip()
    return ""


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


def relevance(text):
    t = norm(text)
    if any(k in t for k in LOCAL):
        return "local"
    if any(k in t for k in REGION):
        return "region"
    return None


def _get(url, timeout=(5, 12)):
    r = requests.get(url, headers={"User-Agent": UA, "Accept": "application/xml, text/xml, */*"}, timeout=timeout)
    r.raise_for_status()
    return r.text


def _when(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.strip().replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        d = parsedate_to_datetime(s)
        return d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def parse_feed(xml_text):
    """Return ('cap', root) for a bare CAP alert, else ('entries', [ {title, link, text, id, when} ])."""
    root = ET.fromstring(xml_text)
    if _local(root.tag) == "alert":
        return "cap", root
    entries = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        link = _text(el, "link")
        if not link:
            for c in _children(el, "link"):          # Atom: <link href="..."/>
                if c.get("href"):
                    link = c.get("href")
                    break
        entries.append({
            "title": _text(el, "title"),
            "link": link,
            "text": _text(el, "description") or _text(el, "summary") or _text(el, "content"),
            "id": _text(el, "guid") or _text(el, "id") or link,
            "when": _text(el, "pubDate") or _text(el, "updated") or _text(el, "published"),
        })
    return "entries", entries


def parse_cap(root):
    """CAP alert element -> dict, or None if it is a cancellation / not an actual alert."""
    if _text(root, "msgType").lower() == "cancel":
        return None
    status = _text(root, "status").lower()
    if status and status not in ("actual",):
        return None
    infos = _children(root, "info")
    if not infos:
        return None
    info = next((i for i in infos if _text(i, "language").lower().startswith("en")), infos[0])
    areas = []
    for a in _children(info, "area"):
        d = _text(a, "areaDesc")
        if d:
            areas.append(d)
    return {
        "id": _text(root, "identifier"),
        "event": _text(info, "event"),
        "headline": _text(info, "headline"),
        "severity": _text(info, "severity"),
        "urgency": _text(info, "urgency"),
        "description": _text(info, "description"),
        "instruction": _text(info, "instruction"),
        "onset": _text(info, "onset") or _text(info, "effective") or _text(root, "sent"),
        "expires": _text(info, "expires"),
        "areas": areas,
        "web": _text(info, "web"),
    }


def _level(text):
    m = re.search(r"\b(red|orange|yellow)\b", norm(text))
    return m.group(1) if m else None


def _kind(text):
    t = norm(text)
    if "watch" in t:
        return "watch"
    if "warning" in t:
        return "warning"
    return "alert"


def _safe_url(u):
    return u if isinstance(u, str) and u.startswith("https://") else None


def build_item(cap, entry):
    """Merge CAP detail (preferred) with the feed entry (fallback) into one dashboard item."""
    cap = cap or {}
    entry = entry or {}
    title = cap.get("headline") or cap.get("event") or entry.get("title") or "Weather alert"
    areas = cap.get("areas") or []
    blob = " ".join([title, cap.get("event", ""), " ".join(areas), cap.get("description", ""),
                     entry.get("title", ""), entry.get("text", "")])
    rel = relevance(" ".join(areas) + " " + title) or relevance(blob)
    if not rel:
        return None
    expires = _when(cap.get("expires"))
    if expires and expires < datetime.now(timezone.utc):
        return None
    onset = _when(cap.get("onset")) or _when(entry.get("when"))
    return {
        "id": cap.get("id") or entry.get("id") or title,
        "title": title,
        "kind": _kind(title + " " + cap.get("event", "")),
        "level": _level(title + " " + cap.get("event", "")),
        "severity": cap.get("severity") or None,
        "areas": areas,
        "relevance": rel,
        # MetService asks that warning text is not altered, so only the headline and areas are shown as published,
        # plus a link to the full warning. No summaries.
        "onset": _iso(onset),
        "expires": _iso(expires),
        "url": _safe_url(cap.get("web")) or _safe_url(entry.get("link")) or PAGE_URL,
    }


_LEVEL_RANK = {"red": 0, "orange": 1, "yellow": 2, None: 3}


def fetch_alerts(get=None):
    get = get or _get
    out = {"ok": False, "fetched_at": _iso(datetime.now(timezone.utc)), "source": FEED_URL, "page": PAGE_URL,
           "n_feed_entries": 0, "n_cap_fetched": 0, "items": [], "error": None, "truncated": False}
    deadline = time.monotonic() + BUDGET_S
    try:
        kind, payload = parse_feed(get(FEED_URL))
    except Exception as e:
        out["error"] = f"feed: {type(e).__name__}: {str(e)[:160]}"
        return out
    items = []
    try:
        if kind == "cap":
            out["n_feed_entries"] = 1
            it = build_item(parse_cap(payload), None)
            items = [it] if it else []
        else:
            out["n_feed_entries"] = len(payload)
            seen = set()
            for e in payload[:MAX_ENTRIES]:
                if time.monotonic() > deadline:
                    out["truncated"] = True      # out of time: report what we have rather than hang
                    break
                cap = None
                link = _safe_url(e.get("link"))
                # A title like "Orange Heavy Rain Warning" can hide the area, so follow each entry's link to its
                # CAP document (the feed is small: one entry per live alert). If that fails, use the entry's own text.
                if link:
                    try:
                        sub_kind, sub = parse_feed(get(link))
                        if sub_kind == "cap":
                            cap = parse_cap(sub)
                            out["n_cap_fetched"] += 1
                            if cap is None:
                                continue          # cancelled, or not an actual alert
                    except Exception:
                        cap = None
                it = build_item(cap, e)
                if it and it["id"] not in seen:
                    seen.add(it["id"])
                    items.append(it)
    except Exception as e:
        out["error"] = f"parse: {type(e).__name__}: {str(e)[:160]}"
        return out
    items.sort(key=lambda i: (0 if i["relevance"] == "local" else 1, _LEVEL_RANK.get(i["level"], 3), i["onset"] or ""))
    out["items"] = items
    out["ok"] = True
    return out

"""Warnings feed parsing, on synthetic RSS / Atom / CAP documents. No network."""
from src import alerts


def cap(ident, headline, area, event="Heavy Rain", status="Actual", msg="Alert", expires="2099-01-01T00:00:00+13:00",
        web="https://www.metservice.com/warnings/x"):
    return f"""<?xml version="1.0"?>
<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>{ident}</identifier><sender>MetService</sender>
<sent>2026-12-04T05:00:00+13:00</sent><status>{status}</status><msgType>{msg}</msgType><scope>Public</scope>
<info><language>en-NZ</language><category>Met</category><event>{event}</event><urgency>Future</urgency>
<severity>Moderate</severity><certainty>Likely</certainty><onset>2026-12-05T06:00:00+13:00</onset>
<expires>{expires}</expires><headline>{headline}</headline><description>Do not alter this text.</description>
<web>{web}</web><area><areaDesc>{area}</areaDesc></area></info></alert>"""


def rss(entries):
    items = "".join(f"<item><title>{t}</title><link>{l}</link><guid>{l}</guid><description>{d}</description>"
                    f"<pubDate>Fri, 04 Dec 2026 05:00:00 +1300</pubDate></item>" for t, l, d in entries)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>MetService</title>{items}</channel></rss>'


def fake_get(docs):
    def get(url, timeout=30):
        if url not in docs:
            raise RuntimeError(f"404 {url}")
        return docs[url]
    return get


def test_filters_sorts_and_drops_cancelled_expired_and_test():
    base = "https://alerts.metservice.com/cap/"
    docs = {
        alerts.FEED_URL: rss([("Orange Heavy Rain Warning", base + "a", ""), ("Yellow Wind Watch", base + "b", ""),
                              ("Red Snow Warning", base + "c", ""), ("Orange Wind Warning", base + "d", ""),
                              ("Heavy Rain Warning", base + "e", ""), ("Test Warning", base + "f", "")]),
        base + "a": cap("A", "Orange Heavy Rain Warning - Central Otago", "Central Otago"),
        base + "b": cap("B", "Yellow Wind Watch - Dunedin", "Dunedin and Coastal Otago", event="Wind"),
        base + "c": cap("C", "Red Snow Warning - Northland", "Northland", event="Snow"),
        base + "d": cap("D", "Orange Wind Warning - Otago", "Otago", msg="Cancel"),
        base + "e": cap("E", "Heavy Rain Warning - Wanaka", "Wānaka", expires="2020-01-01T00:00:00+13:00"),
        base + "f": cap("F", "Orange Wind Warning - Central Otago", "Central Otago", status="Test"),
    }
    res = alerts.fetch_alerts(get=fake_get(docs))
    assert res["ok"] and res["n_feed_entries"] == 6
    ids = [i["id"] for i in res["items"]]
    assert ids == ["A", "B"]                       # local first; Northland, cancelled, expired, test all dropped
    a = res["items"][0]
    assert a["relevance"] == "local" and a["level"] == "orange" and a["kind"] == "warning"
    assert a["areas"] == ["Central Otago"] and a["url"].startswith("https://")
    assert res["items"][1]["relevance"] == "region" and res["items"][1]["kind"] == "watch"
    assert "summary" not in a and "instruction" not in a      # warning text is shown as published, never reshaped


def test_macrons_and_case_do_not_hide_a_match():
    assert alerts.relevance("Heavy Rain Warning - WĀNAKA and Lake Hāwea") == "local"
    assert alerts.relevance("Strong wind watch for Queenstown Lakes") == "local"
    assert alerts.relevance("Snow - Canterbury High Country") is None


def test_entry_text_used_when_cap_link_fails():
    docs = {alerts.FEED_URL: rss([("Red Wind Warning - Queenstown Lakes", "https://alerts.metservice.com/cap/zz", "")])}
    res = alerts.fetch_alerts(get=fake_get(docs))
    assert res["ok"] and len(res["items"]) == 1
    assert res["items"][0]["level"] == "red" and res["items"][0]["relevance"] == "local"


def test_atom_feed_with_href_links():
    atom = ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Orange Wind Warning</title>'
            '<link href="https://alerts.metservice.com/cap/q"/><id>q</id><updated>2026-12-04T05:00:00+13:00</updated></entry></feed>')
    docs = {alerts.FEED_URL: atom, "https://alerts.metservice.com/cap/q": cap("Q", "Orange Wind Warning - Southern Lakes", "Southern Lakes", event="Wind")}
    res = alerts.fetch_alerts(get=fake_get(docs))
    assert [i["id"] for i in res["items"]] == ["Q"]


def test_feed_that_is_a_single_cap_document():
    res = alerts.fetch_alerts(get=fake_get({alerts.FEED_URL: cap("S", "Orange Wind Warning - Central Otago", "Central Otago")}))
    assert res["ok"] and [i["id"] for i in res["items"]] == ["S"]


def test_unsafe_link_is_replaced_with_the_official_page():
    docs = {alerts.FEED_URL: cap("U", "Orange Wind Warning - Central Otago", "Central Otago", web="javascript:alert(1)")}
    res = alerts.fetch_alerts(get=fake_get(docs))
    assert res["items"][0]["url"] == alerts.PAGE_URL


def test_feed_outage_or_garbage_never_raises():
    bad = alerts.fetch_alerts(get=fake_get({}))
    assert bad["ok"] is False and bad["items"] == [] and "feed:" in bad["error"]
    junk = alerts.fetch_alerts(get=fake_get({alerts.FEED_URL: "<html><body>Access denied</body></html>"}))
    assert junk["ok"] is True and junk["items"] == [] and junk["n_feed_entries"] == 0
    broken = alerts.fetch_alerts(get=fake_get({alerts.FEED_URL: "not xml at all"}))
    assert broken["ok"] is False


def test_time_budget_stops_the_loop_and_flags_truncation(monkeypatch):
    base = "https://alerts.metservice.com/cap/"
    docs = {alerts.FEED_URL: rss([(f"Orange Wind Warning {n}", base + str(n), "") for n in range(5)])}
    for n in range(5):
        docs[base + str(n)] = cap(str(n), f"Orange Wind Warning {n} - Central Otago", "Central Otago", event="Wind")
    monkeypatch.setattr(alerts, "BUDGET_S", -1)          # budget already spent
    res = alerts.fetch_alerts(get=fake_get(docs))
    assert res["ok"] and res["truncated"] is True and res["items"] == []      # the dashboard must not read this as "all clear"
    monkeypatch.setattr(alerts, "BUDGET_S", 40)
    assert alerts.fetch_alerts(get=fake_get(docs))["truncated"] is False

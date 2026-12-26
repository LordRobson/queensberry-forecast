"""One-off status report from the deployed site: stations, nowcast, scorecard."""
import json, requests
B = "https://lordrobson.github.io/queensberry-forecast/data/"
L = requests.get(B + "latest.json", timeout=30).json(); S = requests.get(B + "scorecard.json", timeout=30).json()
print("generated", L["generated_at"], "issue", L["issue_time"])
for k, v in L["stations"].items():
    print("STATION", k, {a: v.get(a) for a in ("weight", "n_train", "active", "elev")})
print("NOWCAST", L.get("nowcast")); print("FOEHN_OBS", L.get("foehn_obs"))
print("past rows", len(L.get("past") or []), "obs_qb", len(L.get("obs_qb") or []))
print("SCORE keys", list(S.keys()))
rows = S.get("rows", [])
print("n rows", len(rows)); 
for r in rows:
    if r.get("bucket") in ("all", "1-12h", "13-24h") or r.get("lead") in ("all", "1-12h", "13-24h"):
        print("ROW", json.dumps(r))
print("SKILL", json.dumps(S.get("skill"))[:1200])

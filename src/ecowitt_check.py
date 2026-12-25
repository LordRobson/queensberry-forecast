"""One-off: what does the Ecowitt cloud API return for the owner's station? Prints the shape and values, never keys."""
import requests
from . import ecowitt

c = ecowitt.creds()
print("credentials present:", bool(c))
if c:
    app, api, mac = c
    r = requests.get(ecowitt.URL, params={"application_key": app, "api_key": api, "mac": mac, "call_back": "all", **ecowitt.UNITS}, timeout=30)
    print("http", r.status_code)
    js = r.json() if r.text.strip() else {}
    print("code:", js.get("code"), "msg:", js.get("msg"))
    def walk(d, pre=""):
        for k, v in (d or {}).items():
            if isinstance(v, dict) and "value" not in v:
                walk(v, pre + k + ".")
            else:
                print("  ", pre + k, "=", v if not isinstance(v, dict) else (v.get("value"), v.get("unit"), v.get("time")))
    walk(js.get("data"))
    print("parsed:", ecowitt.parse_real_time(js))

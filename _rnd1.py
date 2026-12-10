"""Drive Render via API: find service, set env keys, deploy, poll status. No secrets printed."""
import os
import time

import httpx

KEY = os.environ["RENDER_API_KEY"]
H = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
BASE = "https://api.render.com/v1"

r = httpx.get(f"{BASE}/services", headers=H, params={"name": "lead-machine", "limit": 5}, timeout=30)
print("list services:", r.status_code)
if r.status_code != 200:
    print(r.text.encode("ascii", "ignore").decode()[:250])
    raise SystemExit(1)
items = r.json()
svc = None
for it in items:
    s = it.get("service") or it
    if s.get("name") == "lead-machine":
        svc = s
        break
if not svc:
    print("service lead-machine NOT FOUND. Found:", [ (i.get('service') or i).get('name') for i in items])
    raise SystemExit(1)
SID = svc["id"]
print("service id:", SID, "| type:", svc.get("serviceDetails", {}).get("runtime") or svc.get("type"))

# set env vars from local .env (values never printed)
env = {}
for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
pairs = [{"key": k, "value": env[k]} for k in ("PAGESPEED_API_KEY", "GOOGLE_MAPS_API_KEY") if env.get(k)]
pairs.append({"key": "LEAD_HOST", "value": "0.0.0.0"})
r = httpx.put(f"{BASE}/services/{SID}/env-vars", headers=H, json=pairs, timeout=60)
print("set env vars:", r.status_code, [p["key"] for p in pairs])

# trigger deploy
r = httpx.post(f"{BASE}/services/{SID}/deploys", headers=H,
               json={"clearCache": "do_not_clear"}, timeout=60)
print("trigger deploy:", r.status_code, r.text.encode("ascii", "ignore").decode()[:200])
deploy_id = (r.json() or {}).get("id") if r.status_code in (200, 201) else None

# poll
deadline = time.time() + 13 * 60
last = None
while time.time() < deadline:
    if deploy_id:
        d = httpx.get(f"{BASE}/services/{SID}/deploys/{deploy_id}", headers=H, timeout=30)
        dep = d.json() if d.status_code == 200 else {}
    else:
        d = httpx.get(f"{BASE}/services/{SID}/deploys", headers=H, params={"limit": 1}, timeout=30)
        arr = d.json() if d.status_code == 200 else []
        dep = (arr[0].get("deploy") or arr[0]) if arr else {}
    status = dep.get("status")
    if status != last:
        print(f"[{time.strftime('%H:%M:%S')}] deploy status: {status} commit={str(dep.get('commit'))[:8]}")
        last = status
    if status in ("live",):
        print("DEPLOY LIVE OK")
        break
    if status in ("build_failed", "update_failed", "deactivated", "canceled"):
        print("DEPLOY FAILED:", status)
        break
    time.sleep(30)
else:
    print("still building after polling window; last:", last)

# service url
r = httpx.get(f"{BASE}/services/{SID}", headers=H, timeout=30)
if r.status_code == 200:
    print("serviceUrl:", (r.json().get("service") or {}).get("serviceDetails", {}).get("url") or r.json().get("serviceDetails", {}).get("url"))

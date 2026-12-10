"""Fetch latest Render deploy logs (tail). Status only."""
import os
import httpx

KEY = os.environ["RENDER_API_KEY"]
H = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
BASE = "https://api.render.com/v1"
SID = "srv-dcd9u2bncjis73a6so50"

r = httpx.get(f"{BASE}/owners", headers=H, timeout=30)
owners = r.json() if r.status_code == 200 else []
first = (owners[0].get("owner") or owners[0]) if owners else {}
owner_id = first.get("id")
print("owners:", r.status_code, "owner found:", bool(owner_id))

# latest deploy id
d = httpx.get(f"{BASE}/services/{SID}/deploys", headers=H, params={"limit": 1}, timeout=30)
arr = d.json() if d.status_code == 200 else []
dep = (arr[0].get("deploy") or arr[0]) if arr else {}
print("latest deploy:", dep.get("id"), dep.get("status"))

def show(label, url, params):
    print("\n===", label, url)
    try:
        rr = httpx.get(url, headers=H, params=params, timeout=60)
        print("status:", rr.status_code)
        txt = rr.text
        try:
            j = rr.json()
            logs = j.get("logs") or j if isinstance(j, list) else j.get("logs", [])
            if isinstance(logs, list):
                for e in logs[-25:]:
                    m = (e.get("message") or "") if isinstance(e, dict) else str(e)
                    print(m.encode("ascii", "ignore").decode()[:200])
                return True
        except Exception:
            pass
        print(txt.encode("ascii", "ignore").decode()[-1800:])
        return rr.status_code == 200
    except Exception as e:
        print("ERR", type(e).__name__, str(e)[:150])
        return False

ok = show("service logs by deploy", f"{BASE}/services/{SID}/logs",
          {"deployId": dep.get("id"), "limit": 100})
if not ok and owner_id:
    show("legacy logs", f"{BASE}/logs",
         {"ownerId": owner_id, "resource": f"type=service,id={SID}", "limit": 100})

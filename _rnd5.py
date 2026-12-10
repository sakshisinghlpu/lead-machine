"""Probe resource identifier shapes for Render logs."""
import os
import httpx

KEY = os.environ["RENDER_API_KEY"]
H = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
B = "https://api.render.com/v1"
SID = "srv-dcd9u2bncjis73a6so50"
o = httpx.get(f"{B}/owners", headers=H, timeout=30).json()
owner = (o[0].get("owner") or o[0])["id"]

for res in (SID, f"service:{SID}", f"service={SID}", f"type=service:{SID}"):
    r = httpx.get(f"{B}/logs", headers=H, timeout=60, params={
        "ownerId": owner, "resource": res, "type": "build", "limit": 100})
    print(res, "->", r.status_code, r.text.encode("ascii", "ignore").decode()[:160] if r.status_code != 200 else "OK")
    if r.status_code == 200:
        j = r.json()
        logs = j.get("logs") if isinstance(j, dict) else j
        for e in (logs or [])[-35:]:
            m = e.get("message", "") if isinstance(e, dict) else str(e)
            print(m.encode("ascii", "ignore").decode()[:220])
        break

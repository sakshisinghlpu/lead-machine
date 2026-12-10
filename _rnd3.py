"""Probe Render log endpoint shapes; print first that works."""
import os
import httpx

KEY = os.environ["RENDER_API_KEY"]
H = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
B = "https://api.render.com/v1"
SID = "srv-dcd9u2bncjis73a6so50"
DEP = "dep-dcdaej3m8hqs739qeor0"

o = httpx.get(f"{B}/owners", headers=H, timeout=30).json()
owner = (o[0].get("owner") or o[0])["id"]

candidates = [
    (f"{B}/services/{SID}/logs", {"ownerId": owner, "limit": 50}),
    (f"{B}/services/{SID}/logs", {"ownerId": owner, "type": "build", "limit": 100}),
    (f"{B}/logs", {"ownerId": owner, "resource": f"type=service,id={SID}", "type": "build", "limit": 100}),
    (f"{B}/services/{SID}/deploys/{DEP}/logs", {"ownerId": owner, "limit": 100}),
    (f"{B}/services/{SID}/logs", {"deployId": DEP, "ownerId": owner, "type": "build", "limit": 100}),
]
for url, params in candidates:
    r = httpx.get(url, headers=H, params=params, timeout=60)
    print("\n---", url.split("v1/")[-1], params, "->", r.status_code)
    if r.status_code == 200:
        try:
            j = r.json()
            logs = j.get("logs") if isinstance(j, dict) else j
            for e in (logs or [])[-30:]:
                m = e.get("message", "") if isinstance(e, dict) else str(e)
                print(m.encode("ascii", "ignore").decode()[:220])
        except Exception:
            print(r.text.encode("ascii", "ignore").decode()[-1500:])
        break
    else:
        print(r.text.encode("ascii", "ignore").decode()[:200])

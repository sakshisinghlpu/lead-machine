"""FastAPI web UI for Lead Machine."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               PlainTextResponse)
from fastapi.templating import Jinja2Templates

from ..core import DATA, DB_PATH, Lead, db
from ..insight import client_concerns, good_bad
from ..pipeline import EXPORT_COLUMNS, discover, discover_batch, export_csv, export_xlsx

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


def _concerns(lead):
    return client_concerns(lead)


def _fromjson_get(blob, key, default=""):
    try:
        return json.loads(blob or "{}").get(key, default)
    except Exception:
        return default


templates.env.filters["fromjson_get"] = _fromjson_get
templates.env.filters["concerns"] = _concerns
templates.env.filters["dim"] = lambda v: v

app = FastAPI(title="Lead Machine", docs_url="/docs")

STATE: dict = {"running": False, "log": [], "last": None}


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    conn = db()
    rows = conn.execute("SELECT payload FROM leads ORDER BY created_at DESC LIMIT 300").fetchall()
    stats = conn.execute("SELECT COUNT(*) c, SUM(verified) v FROM leads").fetchone()
    runs = conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 8").fetchall()
    extra = conn.execute(
        "SELECT SUM(CASE WHEN website != '' THEN 1 ELSE 0 END) w, "
        "SUM(CASE WHEN website = '' THEN 1 ELSE 0 END) nw, "
        "AVG(overall_confidence) ac FROM leads").fetchone()
    conn.close()
    leads = [Lead(**json.loads(r["payload"])) for r in rows]
    db_size_kb = round(DB_PATH.stat().st_size / 1024) if DB_PATH.exists() else 0
    # cross-lead concern totals for the Client Concerns section
    concern_totals: dict[str, int] = {}
    for l in leads:
        for c in client_concerns(l):
            concern_totals[c["concern"]] = concern_totals.get(c["concern"], 0) + c["count"]
    return templates.TemplateResponse(request, "index.html", {
        "leads": leads,
        "total": stats["c"] or 0, "verified": stats["v"] or 0,
        "with_website": (extra["w"] or 0) if extra else 0,
        "no_website": (extra["nw"] or 0) if extra else 0,
        "avg_conf": round(extra["ac"] or 0, 2) if extra else 0,
        "db_path": str(DB_PATH), "db_size_kb": db_size_kb,
        "concern_totals": sorted(concern_totals.items(), key=lambda kv: -kv[1]),
        "runs": [dict(r) for r in runs],
        "running": STATE["running"], "log": STATE["log"][-40:], "last": STATE["last"],
    })


@app.post("/run")
def run(query: str = Form(...), max_leads: int = Form(25), fast: str = Form("false"),
        workers: int = Form(4)):
    if STATE["running"]:
        return JSONResponse({"error": "a run is already in progress"}, status_code=409)

    def progress(msg: str):
        STATE["log"].append(msg)

    STATE["running"] = True
    STATE["log"] = [f"[{datetime.now():%H:%M:%S}] starting: {query}"]
    try:
        stats = discover(query, max_leads=max_leads,
                         skip_lighthouse=str(fast).lower() in ("true", "1", "on"),
                         workers=workers, progress=progress)
        STATE["last"] = stats
    except Exception as e:
        STATE["last"] = {"error": f"{type(e).__name__}: {e}"}
    finally:
        STATE["running"] = False
        STATE["log"].append(f"[{datetime.now():%H:%M:%S}] done")
    return JSONResponse(STATE["last"] or {})


@app.post("/run-batch")
def run_batch(query: str = Form(...), fast: str = Form("false")):
    """Fixed batch: exactly 25 new verified leads (or as many rounds allow)."""
    if STATE["running"]:
        return JSONResponse({"error": "a run is already in progress"}, status_code=409)

    def progress(msg: str):
        STATE["log"].append(msg)

    STATE["running"] = True
    STATE["log"] = [f"[{datetime.now():%H:%M:%S}] batch-25 starting: {query}"]
    try:
        stats = discover_batch(query, target_verified=25, max_rounds=6, depth=2,
                               skip_lighthouse=str(fast).lower() in ("true", "1", "on"),
                               workers=4, progress=progress)
        STATE["last"] = stats
    except Exception as e:
        STATE["last"] = {"error": f"{type(e).__name__}: {e}"}
    finally:
        STATE["running"] = False
        STATE["log"].append(f"[{datetime.now():%H:%M:%S}] done")
    return JSONResponse(STATE["last"] or {})


@app.get("/status")
def status():
    return {"running": STATE["running"], "log": STATE["log"][-40:], "last": STATE["last"]}


@app.get("/lead/{lead_id}", response_class=HTMLResponse)
def lead_detail(request: Request, lead_id: str):
    conn = db()
    row = conn.execute("SELECT payload FROM leads WHERE lead_id=?", (lead_id,)).fetchone()
    arow = conn.execute("SELECT * FROM audits WHERE lead_id=?", (lead_id,)).fetchone()
    conn.close()
    if not row:
        return HTMLResponse("Not found", status_code=404)
    lead = Lead(**json.loads(row["payload"]))
    audit = None
    if arow:
        audit = {"scores": json.loads(arow["scores"]), "findings": json.loads(arow["findings"])}
    goods, bads = good_bad(lead)
    return templates.TemplateResponse(request, "lead.html", {
        "l": lead, "audit": audit, "goods": goods, "bads": bads,
        "concerns": client_concerns(lead),
    })


@app.get("/shot/{lead_id}")
def shot(lead_id: str):
    conn = db()
    arow = conn.execute("SELECT findings FROM audits WHERE lead_id=?", (lead_id,)).fetchone()
    conn.close()
    if not arow:
        return HTMLResponse("none", status_code=404)
    path = json.loads(arow["findings"]).get("screenshot")
    if path and Path(path).exists():
        return FileResponse(path, media_type="image/png")
    return HTMLResponse("none", status_code=404)


@app.get("/report/{lead_id}")
def report_pdf(lead_id: str):
    conn = db()
    row = conn.execute("SELECT payload FROM leads WHERE lead_id=?", (lead_id,)).fetchone()
    conn.close()
    if not row:
        return HTMLResponse("not found", status_code=404)
    lead = Lead(**json.loads(row["payload"]))
    from ..report import REPORT_DIR, render_pdf
    raw = (lead.audit or {}).get("report_pdf") or ""
    path = Path(raw) if raw else None
    if not path or not path.is_file():
        path = render_pdf(lead, REPORT_DIR / f"{lead.lead_id or 'lead'}.pdf")
    if not path.is_file():
        return HTMLResponse("pdf unavailable", status_code=503)
    return FileResponse(path, media_type="application/pdf", filename=f"{lead.business_name[:40]}.pdf")


@app.get("/export.csv")
def csv_out(verified: bool = False):
    p = export_csv(verified_only=verified)
    return PlainTextResponse(p.read_text(encoding="utf-8-sig"), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{p.name}"'})


@app.get("/export.xlsx")
def xlsx_out(verified: bool = False):
    p = export_xlsx(verified_only=verified)
    return FileResponse(p, filename=p.name)


@app.get("/api/leads")
def api_leads(limit: int = 100, verified: bool = False):
    conn = db()
    q = "SELECT payload FROM leads" + (" WHERE verified=1" if verified else "") + f" ORDER BY created_at DESC LIMIT {limit}"
    rows = conn.execute(q).fetchall()
    conn.close()
    return [Lead(**json.loads(r["payload"])).as_dict() for r in rows]


@app.get("/api/export/columns")
def api_columns():
    return EXPORT_COLUMNS


# ---- Laptop -> cloud sync (laptop does heavy work, cloud mirrors it) ----

def _sync_ok(request: Request) -> bool:
    token = os.environ.get("SYNC_TOKEN", "")
    return bool(token) and request.headers.get("x-sync-token", "") == token


@app.post("/sync/db")
async def sync_db(request: Request):
    """Replace the leads DB with the laptop's copy. Header: X-Sync-Token."""
    if not _sync_ok(request):
        return JSONResponse({"error": "bad sync token"}, status_code=401)
    body = await request.body()
    if len(body) < 1024 or not body.startswith(b"SQLite format 3"):
        return JSONResponse({"error": "not a sqlite file"}, status_code=400)
    tmp = DB_PATH.with_suffix(".db.tmp")
    tmp.write_bytes(body)
    os.replace(tmp, DB_PATH)
    return {"ok": True, "bytes": len(body)}


@app.post("/sync/report/{lead_id}")
async def sync_report(request: Request, lead_id: str):
    """Upload one pre-generated PDF report. Header: X-Sync-Token."""
    if not _sync_ok(request):
        return JSONResponse({"error": "bad sync token"}, status_code=401)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", lead_id):
        return JSONResponse({"error": "bad lead id"}, status_code=400)
    body = await request.body()
    if not body.startswith(b"%PDF"):
        return JSONResponse({"error": "not a pdf"}, status_code=400)
    out = DATA / "reports" / f"{lead_id}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(body)
    return {"ok": True, "bytes": len(body)}

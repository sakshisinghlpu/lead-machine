"""CLI: leadmach ..."""
from __future__ import annotations

import json
import os

import typer
from rich.console import Console
from rich.table import Table

from .core import DATA, Lead, db, env
from .pipeline import (
    discover, discover_batch, export_csv, export_google_sheet, export_xlsx,
)

app = typer.Typer(add_completion=False, help="Lead Machine — free B2B lead engine")
console = Console()


@app.command()
def run(
    query: str = typer.Argument(..., help='e.g. "plumber in Austin, Texas"'),
    max_leads: int = typer.Option(25, "--max", "-m"),
    depth: int = typer.Option(3, "--depth", "-d"),
    radius: int = typer.Option(10000, "--radius", "-r"),
    no_audit: bool = typer.Option(False, "--no-audit"),
    no_verify: bool = typer.Option(False, "--no-verify"),
    no_lighthouse: bool = typer.Option(False, "--fast"),
    workers: int = typer.Option(4, "--workers", "-w"),
    allow_old: bool = typer.Option(False, "--allow-old", help="keep leads whose last review is older than 250 days"),
    no_report: bool = typer.Option(False, "--no-report", help="skip per-lead PDF report"),
):
    """Discover + verify + audit leads for one query."""
    stats = discover(
        query, max_leads=max_leads, depth=depth, radius=radius,
        do_audit=not no_audit, do_verify=not no_verify,
        skip_lighthouse=no_lighthouse, workers=workers,
        require_recent_review=not allow_old, do_report=not no_report,
    )
    console.print_json(json.dumps({k: v for k, v in stats.items() if k != "log"}, indent=2))


@app.command()
def batch(
    query: str = typer.Argument(..., help='e.g. "plumber in Austin, Texas"'),
    target: int = typer.Option(25, "--target", help="exact verified leads to deliver (fixed 25)"),
    rounds: int = typer.Option(6, "--rounds"),
    depth: int = typer.Option(2, "--depth", "-d"),
    fast: bool = typer.Option(False, "--fast", help="skip Lighthouse"),
    workers: int = typer.Option(4, "--workers", "-w"),
):
    """Fixed-size batch: search until EXACTLY --target new verified leads (default 25)."""
    stats = discover_batch(query, target_verified=target, max_rounds=rounds,
                           depth=depth, workers=workers, skip_lighthouse=fast,
                           progress=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print_json(json.dumps(stats, indent=2))


@app.command()
def report(lead_id: str = typer.Argument("", help="lead id, or empty for every stored lead")):
    """(Re)generate the per-lead PDF audit report."""
    from .report import render_pdf
    conn = db()
    q = ("SELECT payload FROM leads WHERE lead_id=?" if lead_id
         else "SELECT payload FROM leads")
    rows = conn.execute(q, (lead_id,) if lead_id else ()).fetchall()
    conn.close()
    if not rows:
        console.print("[red]no leads[/red]")
        raise typer.Exit(1)
    for r in rows:
        lead = Lead(**json.loads(r["payload"]))
        p = render_pdf(lead)
        console.print(f"[green]PDF[/green] {lead.business_name[:40]} -> {p}")


@app.command("import-csv")
def import_csv_cmd(
    file: str = typer.Argument(..., help="CSV with business_name,phone,website,address,city,state,type"),
    no_audit: bool = typer.Option(False, "--no-audit"),
    workers: int = typer.Option(4, "--workers", "-w"),
    lighthouse: bool = typer.Option(False, "--lighthouse", help="also run Lighthouse (slow)"),
):
    """Bulk import businesses from a CSV and cross-verify each one."""
    from .pipeline import import_csv
    stats = import_csv(file, do_audit=not no_audit, skip_lighthouse=not lighthouse, workers=workers)
    console.print_json(json.dumps(stats, indent=2))


@app.command()
def refresh(
    days: int = typer.Option(30, "--days", help="re-verify data older than N days"),
    no_audit: bool = typer.Option(False, "--no-audit"),
    lighthouse: bool = typer.Option(False, "--lighthouse"),
    workers: int = typer.Option(4, "--workers", "-w"),
    limit: int = typer.Option(500, "--limit"),
):
    """Re-verify stale leads (data older than N days)."""
    from .pipeline import refresh_stale
    stats = refresh_stale(days, do_audit=not no_audit, skip_lighthouse=not lighthouse,
                          workers=workers, limit=limit)
    console.print_json(json.dumps(stats, indent=2))


@app.command()
def purge(
    days: int = typer.Option(60, "--days", help="delete leads not updated in N days"),
    dry_run: bool = typer.Option(False, "--dry-run"),
):
    """Retention: drop stale leads so the database never grows forever."""
    conn = db()
    rows = conn.execute(
        "SELECT lead_id, payload FROM leads WHERE julianday('now') - julianday(COALESCE(NULLIF(updated_at,''),created_at)) > ?",
        (days,),
    ).fetchall()
    for r in rows:
        lead = Lead(**json.loads(r["payload"]))
        console.print(f"{'would delete' if dry_run else 'deleting'} {lead.business_name[:40]} ({lead.created_at[:10]})")
        if not dry_run:
            conn.execute("DELETE FROM leads WHERE lead_id=?", (r["lead_id"],))
            conn.execute("DELETE FROM audits WHERE lead_id=?", (r["lead_id"],))
    conn.commit()
    conn.close()
    console.print(f"[{'yellow' if dry_run else 'green'}]{len(rows)} leads > {days} days[/]")


@app.command()
def bulk(file: str = typer.Argument(..., help="txt file, one query per line"), **kw):
    """Run many queries from a file."""
    from pathlib import Path
    qs = [l.strip() for l in Path(file).read_text(encoding="utf-8").splitlines() if l.strip()]
    for q in qs:
        console.rule(q)
        discover(q, max_leads=kw.get("max_leads", 25))


@app.command("export")
def export_cmd(
    fmt: str = typer.Option("csv", "--format", "-f", help="csv|xlsx|sheets"),
    verified_only: bool = typer.Option(False, "--verified"),
    sheet_id: str = typer.Option("", "--sheet-id", help="Google Sheet ID"),
    creds: str = typer.Option("", "--creds", help="path to service-account JSON"),
):
    """Export stored leads."""
    if fmt == "csv":
        p = export_csv(verified_only=verified_only)
        console.print(f"[green]CSV ->[/green] {p}")
    elif fmt == "xlsx":
        p = export_xlsx(verified_only=verified_only)
        console.print(f"[green]XLSX ->[/green] {p}")
    elif fmt == "sheets":
        sheet_id = sheet_id or env("LEAD_SHEET_ID")
        creds = creds or env("GOOGLE_SERVICE_ACCOUNT_JSON")
        if not sheet_id or not creds:
            console.print("[red]Need --sheet-id and --creds (or env LEAD_SHEET_ID / GOOGLE_SERVICE_ACCOUNT_JSON)[/red]")
            raise typer.Exit(1)
        creds_json = open(creds, encoding="utf-8").read() if os.path.exists(creds) else creds
        console.print_json(json.dumps(export_google_sheet(sheet_id=sheet_id, creds_json=creds_json, verified_only=verified_only)))
    else:
        console.print("[red]unknown format[/red]")


@app.command()
def ls(limit: int = typer.Option(30, "--limit", "-n"), verified: bool = typer.Option(False, "--verified")):
    """List stored leads."""
    conn = db()
    q = "SELECT payload FROM leads" + (" WHERE verified=1" if verified else "") + f" ORDER BY created_at DESC LIMIT {limit}"
    rows = conn.execute(q).fetchall()
    conn.close()
    t = Table(show_lines=False)
    for c in ("name", "phone", "type", "city", "rating", "reviews", "conf", "verified", "audit"):
        t.add_column(c)
    for r in rows:
        l = Lead(**json.loads(r["payload"]))
        t.add_row(
            l.business_name[:32], l.phone, l.business_type[:16], l.city[:14],
            str(l.rating or ""), str(l.review_count),
            f"{l.overall_confidence:.2f}", "YES" if l.verified else "no",
            str((l.audit or {}).get("scores", {}).get("overall", "")),
        )
    console.print(t)


@app.command("lookup")
def lookup(name: str = typer.Argument(..., help="Business name + city, e.g. 'Royal Flush Plumbing Doraville GA'")):
    """Single business lookup — resolves via search + maps."""
    stats = discover(name, max_leads=3, depth=3, do_audit=True)
    console.print_json(json.dumps(stats, indent=2))


@app.command()
def audit(url: str = typer.Argument(...), fast: bool = typer.Option(False, "--fast")):
    """Audit one website."""
    from .audit import audit_website
    res = audit_website(url, skip_lighthouse=fast)
    console.print_json(json.dumps({"scores": res.get("scores"), "issues": res.get("issues"),
                                   "verdict": res.get("verdict"),
                                   "ai_readiness": res.get("ai_readiness", {}).get("score"),
                                   "mobile": res.get("findings", {}).get("mobile")}, indent=2))


@app.command()
def serve(host: str = typer.Option(None, "--host"), port: int = typer.Option(None, "--port")):
    """Start the web UI. Defaults: host from $LEAD_HOST (127.0.0.1), port from $PORT (8777)."""
    import uvicorn
    host = host or os.environ.get("LEAD_HOST", "127.0.0.1")
    port = port or int(os.environ.get("PORT", "8777"))
    uvicorn.run("lead_stack.web.app:app", host=host, port=port, reload=False)


@app.command()
def doctor():
    """Check every dependency."""
    from .core import GMAPS_EXE, LIGHTHOUSE
    checks = {
        "google_maps_scraper": GMAPS_EXE.exists(),
        "lighthouse_cli": LIGHTHOUSE.exists(),
        "database": DATA.exists(),
    }
    try:
        from playwright.sync_api import sync_playwright
        checks["playwright_python"] = True
    except Exception:
        checks["playwright_python"] = False
    try:
        import ddgs
        checks["ddgs_search"] = True
    except Exception:
        checks["ddgs_search"] = False
    try:
        import dns.resolver
        checks["dnspython"] = True
    except Exception:
        checks["dnspython"] = False
    for k, v in checks.items():
        console.print(f"{'[green]OK[/green]' if v else '[red]MISSING[/red]'}  {k}")
    import os
    optional = {
        "PAGESPEED_API_KEY": bool(os.environ.get("PAGESPEED_API_KEY")),
        "GOOGLE_SERVICE_ACCOUNT_JSON": bool(os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")),
        "LEAD_SHEET_ID": bool(os.environ.get("LEAD_SHEET_ID")),
    }
    for k, v in optional.items():
        console.print(f"{'[green]SET[/green]' if v else '[yellow]optional, unset[/yellow]'}  {k}")


if __name__ == "__main__":
    app()

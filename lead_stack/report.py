"""Per-lead PDF audit report. Rendered from HTML via Playwright Chromium (free, local)."""
from __future__ import annotations

import html as _html
from datetime import datetime, timezone
from pathlib import Path

from .core import AUDIT_DIR, DATA, Lead

REPORT_DIR = DATA / "reports"
REPORT_DIR.mkdir(exist_ok=True)


def _e(v) -> str:
    return _html.escape(str(v if v is not None else ""))


def _badge(v) -> str:
    if not isinstance(v, (int, float)):
        return '<span class="b mute">n/a</span>'
    cls = "ok" if v >= 60 else ("warn" if v >= 40 else "bad")
    return f'<span class="b {cls}">{int(v)}</span>'


def build_html(lead: Lead, peers: list[Lead] | None = None) -> str:
    a = lead.audit or {}
    scores = a.get("scores", {}) if isinstance(a, dict) else {}
    f = a.get("findings", {}) if isinstance(a, dict) else {}
    ai = a.get("ai_readiness", {}) if isinstance(a, dict) else {}
    issues = a.get("issues", []) if isinstance(a, dict) else []
    shot = f.get("screenshot") or ""
    shot_uri = Path(shot).as_uri() if shot and Path(shot).exists() else ""
    mob = f.get("mobile", {}) or {}
    metrics = f.get("mobile_metrics", {}) or {}
    opps = f.get("opportunities", []) or []
    errs = f.get("console_errors", []) or []
    failed = f.get("failed_requests", []) or []
    checks = ai.get("checks", {}) or {}
    prov = lead.provenance or []

    def row(k, v):
        return f"<tr><td class='k'>{_e(k.replace('_', ' '))}</td><td>{_e(v)}</td></tr>"

    score_rows = "".join(row(k, v if v is not None else "—") for k, v in
                         sorted(scores.items(), key=lambda kv: (kv[0] != "overall", kv[0])))
    metric_rows = "".join(row(k, v) for k, v in metrics.items())
    ai_rows = "".join(
        f"<tr><td class='k'>{_e(k.replace('_', ' '))}</td>"
        f"<td>{'PASS' if d.get('pass') else 'FAIL'}</td><td class='mute'>{_e(d.get('detail', ''))}</td></tr>"
        for k, d in checks.items()
    )
    field_rows = "".join(
        f"<tr><td class='k'>{_e(k)}</td><td>{_e(v)}</td>"
        f"<td class='mute'>{_e(', '.join(sorted({p.get('source','') for p in prov if p.get('field') == k})))}</td></tr>"
        for k, v in (lead.field_status or {}).items() if k != "__lead__"
    )
    conflict_rows = "".join(
        f"<tr><td class='k'>{_e(c.get('field'))}</td><td>{_e(c.get('a'))}</td>"
        f"<td>{_e(c.get('b'))}</td><td class='mute'>{_e(c.get('similarity'))}</td></tr>"
        for c in (lead.conflicts or [])
    )
    review_rows = "".join(
        f"<tr><td class='k'>{_e(r.get('author') or 'anonymous')}<br>{_e(r.get('when'))}</td>"
        f"<td>{_e(r.get('rating') or '')}</td><td>{_e(str(r.get('text') or '')[:400])}</td></tr>"
        for r in (lead.reviews or [])[:12]
    )
    from .insight import benchmark, client_concerns, good_bad, growth_plan
    goods, bads = good_bad(lead)
    bench = benchmark(lead, peers) if peers else None
    plan = growth_plan(lead, peers) if peers else []
    good_rows = "".join(f"<li>{_e(g)}</li>" for g in goods) or "<li>—</li>"
    bad_rows = "".join(f"<li>{_e(b)}</li>" for b in bads) or "<li>Nothing critical found</li>"
    concern_rows = "".join(
        f"<tr><td class='k'>{_e(c['concern'].replace('_', ' '))}</td><td>{c['count']}</td>"
        f"<td>{_e(c['example'])}</td><td class='mute'>{_e(c['author'])}</td></tr>"
        for c in client_concerns(lead)
    )
    bench_rows = ""
    comp_rows = ""
    plan_rows = ""
    if bench:
        def _num(v, suffix=""):
            return "n/a" if v is None else f"{v}{suffix}"
        bench_rows = (
            f"<tr><td class='k'>ranked by reviews</td><td><b>#{bench['rank_by_reviews']}</b> of {bench['peers']} businesses in {_e(bench['area'])}</td>"
            f"<td class='k'>ranked by rating + volume</td><td><b>#{bench['rank_by_rating']}</b> of {bench['peers']}</td></tr>"
            f"<tr><td class='k'>your reviews</td><td>{lead.review_count} (area average {_num(bench['area_avg_reviews'])})</td>"
            f"<td class='k'>your rating</td><td>{lead.rating or 'n/a'}★ (area average {_num(bench['area_avg_rating'])})</td></tr>"
            f"<tr><td class='k'>review percentile</td><td>top {_num(bench['reviews_percentile'],'%')} in area</td>"
            f"<td class='k'>market online</td><td>{bench['with_website_pct']}% of area businesses have a website · {bench['verified_pct']}% fully verified</td></tr>"
        )
        comp_rows = "".join(
            f"<tr><td>{_e(c['name'])}</td><td>{_e(c['rating'] or 'n/a')}★</td><td>{c['reviews']}</td>"
            f"<td>{'yes' if c['website'] else 'no'}</td><td>{_e(c['audit'] if c['audit'] is not None else 'n/a')}</td></tr>"
            for c in bench["top_competitors"]
        )
        cur_week = None
        parts = []
        for week, action in plan:
            if week != cur_week:
                if cur_week is not None:
                    parts.append("</ul>")
                parts.append(f"<h3>{_e(week)}</h3><ul>")
                cur_week = week
            parts.append(f"<li>{_e(action)}</li>")
        if cur_week is not None:
            parts.append("</ul>")
        plan_rows = "".join(parts)

    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@500;600;700&family=DM+Sans:opsz,wght@9..40,400;9..40,500;9..40,700&display=swap" rel="stylesheet"><style>
@page {{ size: A4; margin: 14mm 12mm; }}
* {{ box-sizing: border-box; }}
body {{ font: 10.5pt/1.5 "DM Sans", "Segoe UI", system-ui, sans-serif; color: #111111; margin: 0; }}
h1 {{ font-family: Poppins, "DM Sans", sans-serif; font-size: 19pt; margin: 0 0 2mm; letter-spacing: -.02em; }}
h2 {{ font-family: Poppins, "DM Sans", sans-serif; font-size: 11.5pt; margin: 8mm 0 2.5mm; padding-bottom: 1.5mm; border-bottom: 2px solid #C8102E; color: #111111; }}
h3 {{ font-family: Poppins, "DM Sans", sans-serif; color: #C8102E; font-size: 10.5pt; margin: 4mm 0 1.5mm; }}
.sub {{ color: #667085; font-size: 9pt; }}
.b {{ display: inline-block; padding: .6mm 2.4mm; border-radius: 20px; font-weight: 700; font-size: 9pt; }}
.ok {{ background: #e3fbef; color: #0b7a4b; }}
.warn {{ background: #fff4e0; color: #9a5b00; }}
.bad {{ background: #ffe8e9; color: #b3232b; }}
.mute {{ color: #667085; }}
.k {{ color: #667085; width: 34%; }}
table {{ width: 100%; border-collapse: collapse; font-size: 9.5pt; }}
td, th {{ padding: 1.6mm 2mm; border-bottom: 1px solid #eef1f5; vertical-align: top; text-align: left; }}
th {{ font-size: 8pt; text-transform: uppercase; letter-spacing: .05em; color: #667085; }}
.cards {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 3mm; margin-top: 3mm; }}
.card {{ border: 1px solid #e3e8ef; border-radius: 3mm; padding: 3mm; }}
.card .k {{ width: auto; font-size: 7.5pt; text-transform: uppercase; letter-spacing: .04em; }}
.card b {{ display: block; font-size: 14pt; margin-top: 1mm; }}
img {{ width: 100%; border: 1px solid #e3e8ef; border-radius: 2mm; }}
ul {{ margin: 0; padding-left: 4.5mm; }} li {{ margin-bottom: 1mm; }}
.foot {{ margin-top: 6mm; padding-top: 2mm; border-top: 1px solid #d8dde5; color: #667085; font-size: 8pt; }}
</style></head><body>
<div style="font-family:Poppins,sans-serif;font-size:9pt;letter-spacing:.14em;color:#C8102E;font-weight:700">LEAD MACHINE · BUSINESS GROWTH &amp; VISIBILITY REPORT</div>
<h1>{_e(lead.business_name or 'Unnamed business')}</h1>
<div class="sub">
  {_e(lead.business_type)} · {_e(lead.address)}{', ' + _e(lead.city) if lead.city else ''}{', ' + _e(lead.state) if lead.state else ''} {_e(lead.pincode)}<br>
  {_e(lead.phone)}{' · ' + _e(lead.emails[0]) if lead.emails else ''}{' · ' + _e(lead.website) if lead.website else ' · NO WEBSITE'}<br>
  Lead score / confidence: <b>{'%.2f' % (lead.overall_confidence or 0)}</b> · {'VERIFIED' if lead.verified else 'NEEDS REVIEW'}
  · generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}
</div>

<h2>Audit scores</h2>
<div class="cards">
  <div class="card"><span class="k">overall</span><b>{_badge(scores.get('overall'))}</b></div>
  <div class="card"><span class="k">mobile perf</span><b>{_badge(scores.get('mobile_performance'))}</b></div>
  <div class="card"><span class="k">desktop perf</span><b>{_badge(scores.get('desktop_performance'))}</b></div>
  <div class="card"><span class="k">AI readiness</span><b>{_badge(scores.get('ai_readiness'))}</b></div>
</div>
{'<p class="sub" style="margin-top:3mm">Issues: ' + _e(', '.join(issues)) + '</p>' if issues else ''}

<h2>What's working · What to fix</h2>
<table>
<tr><th style="color:#1f7a3d">✓ Working (keep / sell on this)</th><th style="color:#b3122f">✗ Fix (lost jobs here)</th></tr>
<tr><td style="vertical-align:top"><ul>{good_rows}</ul></td><td style="vertical-align:top"><ul>{bad_rows}</ul></td></tr>
</table>
{('<h2>What clients complain about</h2><table><tr><th>concern</th><th>mentions</th><th>example (real review)</th><th>reviewer</th></tr>' + concern_rows + '</table>') if concern_rows else ''}

{('<h2>Your position in ' + _e(bench['area']) + ' — where you rank</h2><table>' + bench_rows + '</table>'
  + ('<h3>Top businesses by reviews in your area</h3><table><tr><th>business</th><th>rating</th><th>reviews</th><th>website</th><th>audit /100</th></tr>' + comp_rows + '</table>') if comp_rows else '') if bench else ''}

{('<h2>Your 30-day growth plan</h2>' + plan_rows) if plan else ''}

<h2>All scores</h2>
<table>{score_rows}</table>

<h2>Core web vitals (mobile)</h2>
<table>{metric_rows or '<tr><td class="mute">Lighthouse did not run (fast mode).</td></tr>'}</table>

<h2>AI readiness</h2>
<table><tr><th>check</th><th>result</th><th>detail</th></tr>{ai_rows or '<tr><td class="mute">n/a</td></tr>'}</table>

<h2>Mobile rendering</h2>
<table>
  <tr><td class="k">viewport meta</td><td>{_e(mob.get('viewport_meta') or 'missing')}</td></tr>
  <tr><td class="k">horizontal overflow</td><td>{_e(mob.get('horizontal_overflow'))}</td></tr>
  <tr><td class="k">tap targets &lt;44px</td><td>{_e(mob.get('tap_targets_small'))} / {_e(mob.get('tap_targets_total'))}</td></tr>
  <tr><td class="k">reachable</td><td>{_e(f.get('reachable'))} · HTTP {_e(f.get('status'))} · https {_e(f.get('https'))}</td></tr>
</table>
{('<p><img src="' + shot_uri + '"></p>') if shot_uri else ''}

{'<h2>Lighthouse opportunities</h2><ul>' + ''.join('<li>' + _e(o.get('title') if isinstance(o, dict) else o) + '</li>' for o in opps[:12]) + '</ul>' if opps else ''}
{'<h2>Console errors</h2><ul>' + ''.join('<li>' + _e(e) + '</li>' for e in errs[:12]) + '</ul>' if errs else ''}
{'<h2>Failed requests</h2><ul>' + ''.join('<li>' + _e(r.get('url')) + ' — ' + _e(r.get('reason')) + '</li>' for r in failed[:12]) + '</ul>' if failed else ''}

{('<h2>Reviews mined (' + str(len(lead.reviews)) + ')</h2><table><tr><th>reviewer</th><th>rating</th><th>text</th></tr>' + review_rows + '</table>') if lead.reviews else ''}

<h2>Field verification</h2>
<table><tr><th>field</th><th>status</th><th>sources</th></tr>{field_rows or '<tr><td class="mute">no fields</td></tr>'}</table>

{'<h2>Conflicts (both values kept)</h2><table><tr><th>field</th><th>value A</th><th>value B</th><th>similarity</th></tr>' + conflict_rows + '</table>' if conflict_rows else ''}

<div class="foot">
Prepared for {_e(lead.business_name or 'your business')} — {_e(lead.city)}{', ' + _e(lead.state) if lead.state else ''}.<br>
Verified across Google Maps, website crawl, OpenStreetMap, DNS/SMTP, and carrier metadata.
Conflicts are never silently resolved. Public contact data only.
</div>
</body></html>"""


def render_pdf(lead: Lead, path: str | Path | None = None, peers: list[Lead] | None = None) -> Path:
    """Write a PDF report. Returns the path (empty file if Chromium is unavailable)."""
    out = Path(path).resolve() if path else REPORT_DIR / f"{lead.lead_id or 'lead'}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    if peers is None:
        try:
            import json as _json
            from .core import db as _db
            _conn = _db()
            _rows = _conn.execute("SELECT payload FROM leads").fetchall()
            _conn.close()
            peers = [Lead(**_json.loads(r["payload"])) for r in _rows]
            if lead.lead_id and not any(p.lead_id == lead.lead_id for p in peers):
                peers.append(lead)
        except Exception:
            peers = [lead]
    doc = build_html(lead, peers)
    html_path = out.with_suffix(".html").resolve()
    html_path.write_text(doc, encoding="utf-8")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
            page = browser.new_page()
            page.goto(html_path.as_uri(), wait_until="load")
            page.pdf(path=str(out), format="A4", print_background=True,
                     margin={"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"})
            browser.close()
    except Exception:
        pass
    return out

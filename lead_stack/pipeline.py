"""Pipeline orchestrator + exporters."""
from __future__ import annotations

import csv
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from .audit import audit_website
from .core import (
    DATA, DB_PATH, Lead, db, is_recent, new_run_id, norm_domain,
    normalize_phone, save_audit, upsert_lead,
)
from .sources import (
    ddg_search, find_website_via_search, maps_record_to_lead, run_google_maps,
)
from .verify import Verifier

MAX_REVIEW_AGE_DAYS = 250

EXPORT_COLUMNS = [
    "lead_id", "business_name", "business_type", "owner_name", "phone", "whatsapp",
    "whatsapp_link", "emails", "website", "website_status", "address", "city", "state", "pincode",
    "country", "rating", "review_count", "latest_review_days", "reviews_count", "reviews_sample", "google_maps_url",
    "place_id", "cid", "overall_confidence", "verified", "field_status",
    "conflicts", "audit_overall", "audit_mobile_perf", "audit_ai_readiness",
    "audit_issues", "query", "created_at",
]


def _flat(lead: Lead) -> dict:
    a = lead.audit or {}
    scores = a.get("scores", {}) if isinstance(a, dict) else {}
    return {
        "lead_id": lead.lead_id,
        "business_name": lead.business_name,
        "business_type": lead.business_type,
        "owner_name": lead.owner_name,
        "phone": lead.phone,
        "whatsapp": lead.whatsapp,
        "whatsapp_link": lead.whatsapp_link,
        "emails": "; ".join(lead.emails),
        "website": lead.website,
        "website_status": "has website" if lead.website else "no website",
        "address": lead.address,
        "city": lead.city,
        "state": lead.state,
        "pincode": lead.pincode,
        "country": lead.country,
        "rating": lead.rating,
        "review_count": lead.review_count,
        "latest_review_days": lead.latest_review_days,
        "reviews_count": len(lead.reviews or []),
        "reviews_sample": " | ".join(
            f"[{r.get('when','')}] {r.get('author','')}: {str(r.get('text',''))[:160]}"
            for r in (lead.reviews or [])[:3]
        ),
        "google_maps_url": lead.google_maps_url,
        "place_id": lead.place_id,
        "cid": lead.cid,
        "overall_confidence": lead.overall_confidence,
        "verified": lead.verified,
        "field_status": json.dumps(lead.field_status),
        "conflicts": json.dumps(lead.conflicts, ensure_ascii=False) if lead.conflicts else "",
        "audit_overall": scores.get("overall", ""),
        "audit_mobile_perf": scores.get("mobile_performance", ""),
        "audit_ai_readiness": scores.get("ai_readiness", ""),
        "audit_issues": "; ".join(a.get("issues", [])) if isinstance(a, dict) else "",
        "query": lead.query,
        "created_at": lead.created_at,
    }


# ------------------------------------------------------------------ discovery

def discover(query: str, *, max_leads: int = 25, depth: int = 3, radius: int = 10000,
             do_verify: bool = True, do_audit: bool = True, do_osm: bool = True,
             do_website: bool = True, skip_lighthouse: bool = False, do_report: bool = True,
             workers: int = 4, require_recent_review: bool = True,
             progress=None) -> dict:
    """Full run: maps -> filter -> verify -> audit -> dedupe insert."""
    run_id = new_run_id()
    stats = {"run_id": run_id, "query": query, "discovered": 0, "filtered_out": 0,
             "inserted": 0, "duplicates": 0, "verified": 0, "audited": 0, "errors": []}

    def log(msg):
        stats.setdefault("log", []).append(msg)
        if progress:
            progress(msg)

    log(f"Running Google Maps scrape: {query}")
    try:
        records = run_google_maps([query], depth=depth, radius=radius, email=False,
                                  extra_reviews=True)
    except Exception as e:
        stats["errors"].append(f"maps: {e}")
        return stats
    stats["discovered"] = len(records)
    log(f"Discovered {len(records)} raw records")

    leads: list[Lead] = []
    for rec in records:
        lead = maps_record_to_lead(rec, query)
        if not lead.business_name:
            continue
        lead.compute_id()
        if require_recent_review:
            if lead.latest_review_days is None:
                if lead.review_count <= 0:
                    stats["filtered_out"] += 1
                    continue
            elif not is_recent(lead.latest_review_days, MAX_REVIEW_AGE_DAYS):
                stats["filtered_out"] += 1
                continue
        if not lead.website:
            # attempt free discovery of a website via DDG
            found = find_website_via_search(lead.business_name, lead.city, lead.state)
            if found:
                lead.website = found
        leads.append(lead)

    log(f"After activity filter: {len(leads)} leads")

    # beat Google's result cap: if the city did not yield enough, sweep its pincodes
    if len(leads) < max_leads and re.search(r"\s+in\s+", query, re.I):
        base, loc = re.split(r"\s+in\s+", query, maxsplit=1, flags=re.I)
        zips: list[str] = []
        for r in records:
            ca = r.get("complete_address")
            z = ca.get("postal_code") if isinstance(ca, dict) else None
            if z and z not in zips:
                zips.append(z)
        seen = {r.get("place_id") for r in records if r.get("place_id")}
        for z in zips[:4]:
            if len(leads) >= max_leads:
                break
            log(f"Expanding search into {z}")
            try:
                extra = run_google_maps([f"{base} in {z}, {loc.split(',')[0].strip()}"],
                                        depth=max(1, depth - 1), radius=radius,
                                        email=False, extra_reviews=True)
            except Exception as e:
                stats["errors"].append(f"expand {z}: {type(e).__name__}")
                continue
            for r in extra:
                pid = r.get("place_id")
                if pid and pid in seen:
                    continue
                seen.add(pid)
                lead = maps_record_to_lead(r, query)
                if not lead.business_name:
                    continue
                lead.compute_id()
                if require_recent_review:
                    if lead.latest_review_days is None and lead.review_count <= 0:
                        continue
                    if lead.latest_review_days is not None and lead.latest_review_days > MAX_REVIEW_AGE_DAYS:
                        continue
                if not lead.website:
                    found = find_website_via_search(lead.business_name, lead.city, lead.state)
                    if found:
                        lead.website = found
                leads.append(lead)
            stats["discovered"] += len(extra)
        log(f"After pincode expansion: {len(leads)} leads")

    leads = leads[: max(max_leads * 2, max_leads)]

    # enrich + verify in parallel
    def work(lead: Lead) -> Lead:
        if do_verify:
            Verifier(lead, do_osm=do_osm, do_website=do_website).run()
        if do_audit:
            lead.audit = audit_website(lead.website, skip_lighthouse=skip_lighthouse)
        return lead

    processed: list[Lead] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(work, l): l for l in leads}
        for f in as_completed(futs):
            try:
                processed.append(f.result())
            except Exception as e:
                stats["errors"].append(f"worker: {type(e).__name__}: {e}")

    conn = db()
    try:
        for lead in processed:
            if lead.audit:
                stats["audited"] += 1
                if do_report:
                    try:
                        from .report import render_pdf
                        lead.audit["report_pdf"] = str(render_pdf(lead))
                    except Exception as e:
                        stats["errors"].append(f"report: {type(e).__name__}: {e}")
            if lead.verified:
                stats["verified"] += 1
            inserted = upsert_lead(conn, lead)
            if inserted:
                stats["inserted"] += 1
                if lead.audit:
                    save_audit(conn, lead.lead_id, lead.website,
                               lead.audit.get("scores", {}), lead.audit.get("findings", {}))
            else:
                stats["duplicates"] += 1
            if stats["inserted"] >= max_leads:
                break
        conn.execute(
            "INSERT OR REPLACE INTO runs (run_id,query,started_at,finished_at,stats,status) VALUES (?,?,?,?,?,?)",
            (run_id, query, datetime.now(timezone.utc).isoformat(timespec="seconds"),
             datetime.now(timezone.utc).isoformat(timespec="seconds"), json.dumps(stats), "done"),
        )
        conn.commit()
    finally:
        conn.close()

    log(f"Inserted {stats['inserted']} new leads ({stats['duplicates']} duplicates skipped)")
    return stats


# ------------------------------------------------------------------ bulk in / refresh

def import_csv(path: str | Path, *, do_audit: bool = True, skip_lighthouse: bool = True,
               workers: int = 4, progress=None) -> dict:
    """Bulk input: CSV/TSV with name, phone, website, address, city, state, type.
    Every row is enriched and cross-verified like a discovered lead."""
    import pandas as pd
    from .core import normalize_phone
    df = pd.read_csv(path, sep=None, engine="python", dtype=str).fillna("")
    cols = {c.lower().strip(): c for c in df.columns}

    def pick(*names):
        for n in names:
            if n in cols:
                return cols[n]
        return None

    c_name = pick("business_name", "name", "business", "company")
    if not c_name:
        raise ValueError("CSV needs a business_name/name column")
    c_phone, c_site = pick("phone", "telephone"), pick("website", "url", "site")
    c_addr, c_city, c_state = pick("address", "street"), pick("city"), pick("state", "province")
    c_type, c_owner = pick("business_type", "type", "category"), pick("owner", "owner_name")
    c_email = pick("email", "emails")

    stats = {"imported": 0, "verified": 0, "duplicates": 0, "errors": []}
    leads: list[Lead] = []
    for _, row in df.iterrows():
        name = str(row.get(c_name, "")).strip()
        if not name:
            continue
        lead = Lead(
            business_name=name,
            phone=normalize_phone(str(row.get(c_phone, "") or ""), "US") if c_phone else "",
            website=str(row.get(c_site, "") or "").strip() if c_site else "",
            address=str(row.get(c_addr, "") or "").strip() if c_addr else "",
            city=str(row.get(c_city, "") or "").strip() if c_city else "",
            state=str(row.get(c_state, "") or "").strip() if c_state else "",
            business_type=str(row.get(c_type, "") or "").strip() if c_type else "",
            owner_name=str(row.get(c_owner, "") or "").strip() if c_owner else "",
            emails=[e.strip() for e in str(row.get(c_email, "") or "").replace(";", ",").split(",") if e.strip()] if c_email else [],
            country="US",
            query=f"csv:{Path(path).name}",
        )
        lead.compute_id()
        leads.append(lead)

    def work(lead: Lead) -> Lead:
        Verifier(lead, do_osm=False, do_website=bool(lead.website), base_source="csv").run()
        lead.socials = lead.socials or {}
        if do_audit:
            lead.audit = audit_website(lead.website, skip_lighthouse=skip_lighthouse)
        return lead

    processed: list[Lead] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(work, l): l for l in leads}
        for f in as_completed(futs):
            try:
                processed.append(f.result())
            except Exception as e:
                stats["errors"].append(f"{type(e).__name__}: {e}")

    conn = db()
    try:
        for lead in processed:
            if lead.verified:
                stats["verified"] += 1
            if upsert_lead(conn, lead):
                stats["imported"] += 1
                if lead.audit:
                    save_audit(conn, lead.lead_id, lead.website,
                               lead.audit.get("scores", {}), lead.audit.get("findings", {}))
            else:
                stats["duplicates"] += 1
    finally:
        conn.close()
    if progress:
        progress(f"imported {stats['imported']} ({stats['verified']} verified)")
    return stats


def refresh_stale(days: int = 30, *, do_audit: bool = True, skip_lighthouse: bool = True,
                  workers: int = 4, limit: int = 500, progress=None) -> dict:
    """Re-verify leads whose data is older than N days."""
    conn = db()
    rows = conn.execute(
        "SELECT payload FROM leads WHERE julianday('now') - julianday(COALESCE(NULLIF(updated_at,''),created_at)) > ? LIMIT ?",
        (days, limit),
    ).fetchall()
    conn.close()
    stats = {"checked": len(rows), "verified": 0, "updated": 0, "errors": []}
    if not rows:
        return stats

    def work(lead: Lead) -> Lead:
        lead.provenance = []
        lead.field_status = {}
        Verifier(lead, do_osm=True, do_website=bool(lead.website)).run()
        if do_audit:
            lead.audit = audit_website(lead.website, skip_lighthouse=skip_lighthouse)
        return lead

    fresh: list[Lead] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(work, Lead(**json.loads(r["payload"]))): None for r in rows}
        for f in as_completed(futs):
            try:
                fresh.append(f.result())
            except Exception as e:
                stats["errors"].append(f"{type(e).__name__}: {e}")

    conn = db()
    try:
        for lead in fresh:
            if lead.verified:
                stats["verified"] += 1
            conn.execute(
                "UPDATE leads SET payload=?, verified=?, updated_at=? WHERE lead_id=?",
                (json.dumps(lead.as_dict(), ensure_ascii=False), int(lead.verified),
                 datetime.now(timezone.utc).isoformat(timespec="seconds"), lead.lead_id),
            )
            stats["updated"] += 1
            if lead.audit:
                save_audit(conn, lead.lead_id, lead.website,
                           lead.audit.get("scores", {}), lead.audit.get("findings", {}))
        conn.commit()
    finally:
        conn.close()
    if progress:
        progress(f"refreshed {stats['updated']} leads, {stats['verified']} verified")
    return stats


# ------------------------------------------------------------------ exporters

def export_csv(path: str | Path | None = None, *, verified_only: bool = False) -> Path:
    path = Path(path) if path else DATA / f"leads_{datetime.now():%Y%m%d_%H%M%S}.csv"
    conn = db()
    q = "SELECT payload FROM leads" + (" WHERE verified=1" if verified_only else "")
    rows = conn.execute(q).fetchall()
    conn.close()
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=EXPORT_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            lead = Lead(**json.loads(r["payload"]))
            w.writerow(_flat(lead))
    return path


def export_xlsx(path: str | Path | None = None, *, verified_only: bool = False) -> Path:
    import pandas as pd
    path = Path(path) if path else DATA / f"leads_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    conn = db()
    q = "SELECT payload FROM leads" + (" WHERE verified=1" if verified_only else "")
    rows = conn.execute(q).fetchall()
    conn.close()
    data = [_flat(Lead(**json.loads(r["payload"]))) for r in rows]
    df = pd.DataFrame(data, columns=EXPORT_COLUMNS)
    df.to_excel(path, index=False)
    return path


def export_google_sheet(*, sheet_id: str, creds_json: str, worksheet: str = "leads",
                        verified_only: bool = False) -> dict:
    """Push to a Google Sheet using a service account. Free (Google Cloud free tier)."""
    import gspread
    from google.oauth2.service_account import Credentials
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(json.loads(creds_json), scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(sheet_id)
    try:
        ws = sh.worksheet(worksheet)
        ws.clear()
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=worksheet, rows=1000, cols=len(EXPORT_COLUMNS))
    conn = db()
    q = "SELECT payload FROM leads" + (" WHERE verified=1" if verified_only else "")
    rows = conn.execute(q).fetchall()
    conn.close()
    data = [_flat(Lead(**json.loads(r["payload"]))) for r in rows]
    values = [EXPORT_COLUMNS] + [[str(d.get(c, "")) for c in EXPORT_COLUMNS] for d in data]
    ws.update(values, "A1")
    return {"rows": len(data), "url": sh.url}


def discover_batch(query: str, *, target_verified: int = 25, max_rounds: int = 6,
                   depth: int = 2, workers: int = 4, skip_lighthouse: bool = False,
                   progress=None) -> dict:
    """Fixed-size batch: keep searching (pincode/neighbourhood expansion inside
    discover) until exactly `target_verified` NEW verified leads are inserted,
    or max_rounds is exhausted. Never returns more verified than the target
    from the final round's count — rounds insert at most the remaining need
    only if discover honours max_leads, so we re-count from the DB each round.
    """
    def log(msg):
        if progress:
            progress(msg)

    start = db()
    base_verified = start.execute("SELECT COUNT(*) c FROM leads WHERE verified=1").fetchone()["c"] or 0
    base_ids = {r[0] for r in start.execute("SELECT lead_id FROM leads WHERE verified=1").fetchall()}
    start.close()

    totals = {"query": query, "target_verified": target_verified, "rounds": [],
              "new_verified": 0, "inserted": 0, "discovered": 0, "filtered_out": 0,
              "errors": []}
    need = target_verified
    for rnd in range(1, max_rounds + 1):
        if need <= 0:
            break
        log(f"[batch] round {rnd}/{max_rounds}: target {target_verified} verified, "
            f"still need {need}")
        stats = discover(query, max_leads=max(25, need * 2), depth=depth,
                         workers=workers, skip_lighthouse=skip_lighthouse,
                         progress=progress)
        totals["rounds"].append({k: stats.get(k) for k in
                                 ("run_id", "discovered", "filtered_out", "inserted", "verified", "errors")})
        totals["discovered"] += stats.get("discovered", 0) or 0
        totals["filtered_out"] += stats.get("filtered_out", 0) or 0
        totals["inserted"] += stats.get("inserted", 0) or 0
        totals["errors"].extend(stats.get("errors") or [])

        conn = db()
        now_verified = conn.execute("SELECT COUNT(*) c FROM leads WHERE verified=1").fetchone()["c"] or 0
        conn.close()
        new_verified = max(0, now_verified - base_verified)
        totals["new_verified"] = new_verified
        need = target_verified - new_verified
        log(f"[batch] round {rnd} done: +{stats.get('verified', 0)} verified "
            f"(batch total {new_verified}/{target_verified})")

    totals["complete"] = totals["new_verified"] >= target_verified

    # Exact-size guarantee: if the last round overshot, keep the first
    # `target_verified` new verified leads and demote the extras to
    # "review" (kept in DB, available for the next batch — never deleted).
    if totals["new_verified"] > target_verified:
        conn = db()
        rows = conn.execute(
            "SELECT lead_id, payload FROM leads WHERE verified=1 ORDER BY created_at ASC"
        ).fetchall()
        new_ids = [r["lead_id"] for r in rows if r["lead_id"] not in base_ids]
        extras = new_ids[target_verified:]
        for lid in extras:
            lead_row = conn.execute("SELECT payload FROM leads WHERE lead_id=?", (lid,)).fetchone()
            if lead_row:
                lead = Lead(**json.loads(lead_row["payload"]))
                lead.verified = False
                lead.field_status = {**(lead.field_status or {}), "__lead__": "batch-overflow-demoted"}
                conn.execute("UPDATE leads SET verified=0, payload=? WHERE lead_id=?",
                             (json.dumps(lead.as_dict()), lid))
        conn.commit()
        conn.close()
        totals["new_verified"] = target_verified
        totals["complete"] = True
        totals["overflow_demoted"] = len(extras)
        log(f"[batch] demoted {len(extras)} overflow verified -> review (exact target kept: {target_verified})")
    return totals

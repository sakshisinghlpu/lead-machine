"""Client-concern mining from reviews + one-page good/bad summary for a lead."""
from __future__ import annotations

import re

CONCERNS: dict[str, str] = {
    "price": r"expensive|overcharg|rip.?off|pricey|too much|charged.*\$|estimate.*higher|bait",
    "delay_slow": r"late|waited|waiting|slow|took (days|weeks|forever)|reschedul|delay",
    "no_show": r"no.?show|never showed|didn'?t show|did not show|forgot.*appointment",
    "rude_unprofessional": r"rude|unprofessional|disrespect|argument|yelling|pushy|salesy",
    "upsell_pressure": r"upsell|trying to sell|pushed (me|us)|unnecessary (work|repair)|scare tactic",
    "poor_quality": r"poor quality|shoddy|sloppy|leak.*(again|still)|broke again|worse than|botched",
    "no_callback": r"no (one )?(called|call back|response|answer)|never (called|responded|returned)|voicemail",
    "messy_site": r"left (a )?mess|dirty|damaged.*(floor|wall|property)|muddy",
    "hidden_fees": r"hidden (fee|charge)|surprise (fee|charge)|extra charge.*not told|fee.*not disclosed",
}

_AI_FIX = {
    "llms_txt": "Add an llms.txt so AI assistants can cite the business accurately",
    "robots_txt": "Fix robots.txt — AI crawlers are blocked or the file is missing",
    "schema_jsonld": "Add LocalBusiness schema (JSON-LD) so Google/AI surfaces name, phone, hours, reviews",
    "semantic_headings": "Improve heading structure (one clear H1, descriptive H2s per service)",
    "meta_description": "Add a meta description per page for search/AI snippets",
    "open_graph": "Add Open Graph tags so shared links show name, rating and phone",
    "content_depth": "Add service-area and FAQ content depth (currently thin)",
}


def client_concerns(lead) -> list[dict]:
    """What clients complain about, mined from mined review texts. Max 1 example each."""
    out: list[dict] = []
    reviews = lead.reviews or []
    for name, pat in CONCERNS.items():
        rx = re.compile(pat, re.I)
        hits = [r for r in reviews if rx.search(str(r.get("text") or ""))]
        if hits:
            out.append({"concern": name, "count": len(hits),
                        "example": str(hits[0].get("text") or "")[:220],
                        "author": hits[0].get("author") or "anonymous"})
    out.sort(key=lambda c: -c["count"])
    return out


def good_bad(lead) -> tuple[list[str], list[str]]:
    """One-page honest summary: what's working vs what to fix (plain strings)."""
    goods: list[str] = []
    bads: list[str] = []
    a = lead.audit or {}
    scores = a.get("scores", {}) if isinstance(a, dict) else {}
    ai = a.get("ai_readiness", {}) if isinstance(a, dict) else {}
    checks = ai.get("checks", {}) or {}

    if lead.verified:
        goods.append("Business details cross-verified across 2+ independent sources")
    if lead.website:
        goods.append(f"Has a website: {lead.website}")
    else:
        bads.append("NO WEBSITE — invisible in AI search and most map clicks; biggest lost-job leak")
    if lead.rating and lead.review_count:
        goods.append(f"Rating {lead.rating}★ from {lead.review_count} reviews")
    if lead.latest_review_days is not None and lead.latest_review_days <= 90:
        goods.append(f"Actively reviewed recently (last review {lead.latest_review_days} days ago)")
    if lead.owner_name:
        goods.append(f"Owner identified: {lead.owner_name} (use first-name outreach)")
    if lead.emails:
        goods.append(f"{len(lead.emails)} business email(s) found")
    if lead.socials:
        goods.append("Linked profiles: " + ", ".join(sorted(lead.socials.keys())))

    for name, fix in _AI_FIX.items():
        d = checks.get(name)
        if d and not d.get("pass"):
            bads.append(fix)
        elif d and d.get("pass"):
            goods.append(f"AI-ready: {name.replace('_', ' ')}")

    mob_p = scores.get("mobile_performance")
    if mob_p is not None:
        (goods if mob_p >= 60 else bads).append(f"Mobile speed score {mob_p}/100")
    ai_s = scores.get("ai_readiness")
    if ai_s is not None and ai_s < 50:
        bads.append(f"AI visibility score only {ai_s}/100 — chat/voice/AI-search ready fixes needed")

    for c in client_concerns(lead):
        bads.append(f"Clients complain about: {c['concern'].replace('_', ' ')} ({c['count']} review mention(s))")

    if not lead.phone:
        bads.append("No phone number found — cannot call")
    if not lead.emails:
        bads.append("No email found — outreach limited to calls/forms")

    # de-dupe, keep order
    goods = list(dict.fromkeys(goods))
    bads = list(dict.fromkeys(bads))
    return goods, bads


def benchmark(lead, all_leads) -> dict:
    """Where this business ranks among researched peers in its area.

    Peers = same city (falls back to all leads). Ranked by review count and
    by rating separately; competitor table = top peers by review count.
    """
    def same_city(a, b):
        return (a or "").strip().lower() == (b or "").strip().lower() and bool((a or "").strip())

    peers = [l for l in all_leads if same_city(l.city, lead.city)] or list(all_leads)
    others = [l for l in peers if l.lead_id != lead.lead_id] or peers

    def rank_of(key):
        ordered = sorted(peers, key=lambda l: (key(l) or 0), reverse=True)
        for i, l in enumerate(ordered, 1):
            if l.lead_id == lead.lead_id:
                return i, len(ordered)
        return None, len(ordered)

    rank_reviews, n = rank_of(lambda l: l.review_count or 0)
    rank_rating, _ = rank_of(lambda l: (l.rating or 0) * ((l.review_count or 0) ** 0.5))

    def avg(vals):
        vals = [v for v in vals if v is not None]
        return round(sum(vals) / len(vals), 2) if vals else None

    top = sorted(others, key=lambda l: (l.review_count or 0), reverse=True)[:5]
    return {
        "area": lead.city or lead.state or "your area",
        "peers": n,
        "rank_by_reviews": rank_reviews,
        "rank_by_rating": rank_rating,
        "reviews_percentile": round(100 * (1 - (rank_reviews - 1) / max(1, n)), 1) if rank_reviews else None,
        "area_avg_rating": avg([l.rating for l in others]),
        "area_avg_reviews": avg([l.review_count for l in others]),
        "with_website_pct": round(100 * sum(1 for l in peers if l.website) / max(1, n)),
        "verified_pct": round(100 * sum(1 for l in peers if l.verified) / max(1, n)),
        "top_competitors": [
            {"name": l.business_name, "rating": l.rating, "reviews": l.review_count,
             "website": bool(l.website),
             "audit": (l.audit or {}).get("scores", {}).get("overall") if isinstance(l.audit, dict) else None}
            for l in top
        ],
    }


def growth_plan(lead, all_leads=None) -> list[tuple[str, str]]:
    """30-day improvement plan derived from this lead's fix-list. (week, action)"""
    _, bads = good_bad(lead)
    weeks = ["Week 1 — Quick wins", "Week 2 — Visibility", "Week 3 — Trust & reviews", "Week 4 — AI & conversions"]
    plan: list[tuple[str, str]] = []
    for i, b in enumerate(bads[:8]):
        plan.append((weeks[min(i // 2, 3)], b))
    if not lead.website:
        plan.insert(0, (weeks[0], "Launch a fast mobile website (name, phone, services, reviews, tap-to-call)"))
    if lead.latest_review_days is not None and lead.latest_review_days > 60:
        plan.append((weeks[2], "Ask recent happy customers for Google reviews this week"))
    return plan

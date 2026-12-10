"""Discovery + enrichment sources. All free / no-key."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .core import (
    GMAPS_EXE, Lead, norm_domain, normalize_address, normalize_name,
    normalize_phone, phone_info, valid_email,
)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def _client(timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
    )


# ============================================================ 1. GOOGLE MAPS

def _days_since(iso: str | None) -> int | None:
    if not iso:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(iso.replace("Z", "+0000"), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0, (datetime.now(timezone.utc) - dt).days)
        except ValueError:
            continue
    return None


def _days_from_ago(text: str) -> int | None:
    """Parse '8 months ago', 'a year ago', '3 weeks ago'."""
    if not text:
        return None
    t = text.lower().strip()
    m = re.search(r"(\d+|a|an)\s+(second|minute|hour|day|week|month|year)", t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    unit = m.group(2)
    mult = {"second": 0, "minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}[unit]
    return n * mult


def _iter_reviews(rec: dict):
    for key in ("user_reviews", "reviews", "user_reviews_extended"):
        blob = rec.get(key)
        if not blob:
            continue
        if isinstance(blob, str):
            try:
                blob = json.loads(blob)
            except Exception:
                continue
        if isinstance(blob, dict):
            blob = blob.get("reviews") or list(blob.values())
        if isinstance(blob, list):
            for it in blob:
                if isinstance(it, dict):
                    yield it


def extract_reviews(rec: dict, limit: int = 12) -> list[dict]:
    """Up to `limit` public reviews: author, rating, text, when."""
    out: list[dict] = []
    for it in _iter_reviews(rec):
        text = str(it.get("text_original") or it.get("Description") or it.get("text") or "").strip()
        author = ""
        for k in ("name", "author_name", "author", "Name"):
            v = it.get(k)
            if isinstance(v, str) and v.strip():
                author = v.strip()[:60]
                break
        rating = it.get("rating") or it.get("star_rating") or it.get("Rating")
        when = ""
        micros = it.get("posted_at_unix_micros") or it.get("updated_at_unix_micros")
        if micros:
            try:
                when = datetime.fromtimestamp(int(micros) / 1_000_000, tz=timezone.utc).strftime("%Y-%m-%d")
            except (ValueError, OSError, OverflowError):
                when = ""
        if not when:
            when = str(it.get("When") or it.get("when") or it.get("date") or "")[:40]
        if not (text or author):
            continue
        out.append({"author": author, "rating": rating, "when": when,
                    "text": text[:600], "source": "google_maps"})
        if len(out) >= limit:
            break
    return out


def _web_reviews(soup: Any, limit: int = 6) -> list[dict]:
    """Testimonials published on the business's own site."""
    out: list[dict] = []
    seen: set[str] = set()
    for sel in ("blockquote", "[class*=testimonial] p", "[class*=review] p",
                "[itemprop=reviewBody]", "[class*=testimonial]"):
        for el in soup.select(sel):
            t = " ".join(el.get_text(" ", strip=True).split())
            if not (40 <= len(t) <= 700) or t in seen:
                continue
            seen.add(t)
            out.append({"author": "", "rating": None, "when": "",
                        "text": t, "source": "website"})
            if len(out) >= limit:
                return out
    return out


def yelp_reviews(url: str, limit: int = 6) -> list[dict]:
    """Best-effort public Yelp reviews for a business page. Empty when blocked."""
    if not url or "yelp." not in url:
        return []
    out: list[dict] = []
    try:
        r = httpx.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
                      timeout=15.0, follow_redirects=True)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "lxml")
        for tag in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(tag.string or "")
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            for rev in data.get("review") or []:
                if not isinstance(rev, dict):
                    continue
                body = rev.get("reviewBody") or rev.get("description") or ""
                author = rev.get("author") or {}
                if isinstance(author, dict):
                    author = author.get("name") or ""
                if body:
                    out.append({"author": str(author)[:60], "rating": None,
                                "when": str(rev.get("datePublished") or "")[:10],
                                "text": str(body)[:600], "source": "yelp"})
                if len(out) >= limit:
                    return out
        for card in soup.select('[class*="review"] p, ul[class*="reviews"] li p'):
            t = " ".join(card.get_text(" ", strip=True).split())
            if 40 <= len(t) <= 600:
                out.append({"author": "", "rating": None, "when": "",
                            "text": t, "source": "yelp"})
            if len(out) >= limit:
                break
    except Exception:
        return out
    return out


def merge_reviews(*groups: list[dict], limit: int = 14) -> list[dict]:
    """Combine review lists from several sources, dropping duplicates."""
    out: list[dict] = []
    seen: set[str] = set()
    for g in groups:
        for r in g or []:
            key = re.sub(r"\W+", "", str(r.get("text", "")).lower())[:120]
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(r)
            if len(out) >= limit:
                return out
    return out


def _latest_review_days(rec: dict) -> int | None:
    candl: list[int] = []
    for it in _iter_reviews(rec):
        micros = it.get("posted_at_unix_micros") or it.get("updated_at_unix_micros")
        if micros:
            try:
                dt = datetime.fromtimestamp(int(micros) / 1_000_000, tz=timezone.utc)
                candl.append(max(0, (datetime.now(timezone.utc) - dt).days))
                continue
            except (ValueError, OSError, OverflowError):
                pass
        for dk in ("date", "review_datetime_utc", "published_at_date", "iso_date"):
            d = _days_since(str(it.get(dk) or ""))
            if d is not None:
                candl.append(d)
                break
        else:
            d = _days_from_ago(str(it.get("When") or it.get("when") or ""))
            if d is not None:
                candl.append(d)
    return min(candl) if candl else None


STAFF_NAME_HINT = re.compile(
    r"(?:thank(?:s| you)?|spoke (?:with|to)|worked with|talked to|call(?:ed)?|"
    r"owner|technician|tech|installer|mike|helped by|from)\.?\s+([A-Z][a-z]{2,15})\b")


def _staff_from_reviews(rec: dict, limit: int = 10) -> list[str]:
    """Names appearing in >=2 reviews or after a staff-context phrase."""
    counts: dict[str, int] = {}
    context: set[str] = set()
    title_words = {w.lower() for w in re.findall(r"[A-Za-z]+", str(rec.get("title") or ""))}
    stop = {"The", "This", "They", "Very", "Great", "Good", "Highly", "Would", "Our",
            "His", "Her", "Their", "After", "When", "Been", "Have", "Just", "Only",
            "I", "We", "My", "He", "She", "It", "And", "But", "For", "Not", "Was",
            "Overall", "Also", "Even", "Both", "All", "Any", "Can", "Will", "Get",
            "Had", "Did", "Does", "Now", "New", "One", "Two", "Day", "Time", "Work",
            "Service", "Company", "Team", "Price", "Quality", "Job", "Came", "Called",
            "Thanks", "Thank", "Excellent", "Amazing", "Awesome", "Perfect", "Fast"}
    for rv in _iter_reviews(rec):
        text = str(rv.get("text_original") or rv.get("Description") or "")
        if not text:
            continue
        for m in re.finditer(r"\b([A-Z][a-z]{2,15})\b", text):
            n = m.group(1)
            if n in stop or n.lower() in title_words:
                continue
            counts[n] = counts.get(n, 0) + 1
        for m in STAFF_NAME_HINT.finditer(text):
            if m.group(1) not in stop and m.group(1).lower() not in title_words:
                context.add(m.group(1))
    scored = {n: c for n, c in counts.items() if c >= 2}
    for n in context:
        if counts.get(n, 0) >= 2 or n not in scored:
            scored.setdefault(n, counts.get(n, 1))
    return [n for n, _ in sorted(scored.items(), key=lambda kv: -kv[1])][:limit]


def run_google_maps(queries: list[str], *, depth: int = 3, radius: int = 10000,
                    lang: str = "en", email: bool = False, extra_reviews: bool = True,
                    concurrency: int = 2, timeout_s: int = 1800) -> list[dict]:
    """Invoke the local Go scraper. Returns raw JSON records."""
    if not GMAPS_EXE.exists():
        raise FileNotFoundError(f"google-maps-scraper not found at {GMAPS_EXE}")
    with tempfile.TemporaryDirectory() as td:
        qfile = Path(td) / "queries.txt"
        qfile.write_text("\n".join(queries), encoding="utf-8")
        out = Path(td) / "out.json"
        cmd = [
            str(GMAPS_EXE), "-input", str(qfile), "-json", "-results", str(out),
            "-depth", str(depth), "-radius", str(radius), "-lang", lang,
            "-c", str(concurrency),
        ]
        if email:
            cmd.append("-email")
        if extra_reviews:
            cmd.append("-extra-reviews")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s,
                              encoding="utf-8", errors="replace")
        if not out.exists():
            raise RuntimeError(f"gmaps scraper failed: {(proc.stderr or '')[-800:]}")
        raw = out.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return []
    if raw.startswith("["):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
    out_records = []
    for line in raw.splitlines():
        line = line.strip().rstrip(",")
        if not line or line in ("[", "]"):
            continue
        try:
            out_records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out_records


def _owner_name(raw: Any) -> str:
    if isinstance(raw, dict):
        name = str(raw.get("name") or "").strip()
        return re.sub(r"\s*\((owner|proprietor|manager)\)\s*$", "", name, flags=re.I)
    s = str(raw or "").strip()
    return re.sub(r"\s*\((owner|proprietor|manager)\)\s*$", "", s, flags=re.I)


def maps_record_to_lead(rec: dict, query: str = "") -> Lead:
    addr = rec.get("complete_address") or {}
    if isinstance(addr, str):
        addr = {}
    country = (addr.get("country") or rec.get("country_code") or "US").upper()
    street = ", ".join(x for x in [addr.get("street"), addr.get("borough")] if x)
    phone = normalize_phone(str(rec.get("phone") or ""), country)
    emails: list[str] = []
    raw_emails = rec.get("emails")
    if isinstance(raw_emails, list):
        emails = [e for e in raw_emails if valid_email(e)]
    elif isinstance(raw_emails, str) and raw_emails:
        emails = [e for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", raw_emails) if valid_email(e)]

    website = (rec.get("web_site") or rec.get("website") or "").strip()
    owner = _owner_name(rec.get("owner"))
    title = (rec.get("title") or "").strip()
    if owner and normalize_name(owner) == normalize_name(title):
        owner = ""  # Google often echoes the business name as "owner" — not a person
    pinfo = phone_info(phone, country)
    status = str(rec.get("status") or "").lower()
    permanently_closed = "closed" in status and "permanently" in status

    lead = Lead(
        business_name=(rec.get("title") or "").strip(),
        phone=phone,
        owner_name=owner,
        address=street or (rec.get("address") or ""),
        business_type=(rec.get("category") or "").strip(),
        city=addr.get("city") or "",
        state=addr.get("state") or "",
        pincode=addr.get("postal_code") or "",
        country=country,
        latitude=rec.get("latitude"),
        longitude=rec.get("longitude"),
        website=website,
        emails=sorted(set(emails)),
        whatsapp=phone,
        whatsapp_link=pinfo["whatsapp_link"],
        google_maps_url=(rec.get("link") or ""),
        place_id=(rec.get("place_id") or ""),
        cid=(rec.get("cid") or ""),
        rating=rec.get("review_rating"),
        review_count=int(rec.get("review_count") or 0),
        latest_review_days=_latest_review_days(rec),
        team_members=_staff_from_reviews(rec),
        reviews=extract_reviews(rec),
        query=query,
    )
    if permanently_closed:
        lead.business_type = (lead.business_type + " [PERMANENTLY CLOSED]").strip()
    lead.field_status = {k: "single-source" for k in
                         ("business_name", "phone", "address", "business_type", "city", "state")
                         if getattr(lead, k)}
    return lead


# ============================================================ 2. OPENSTREETMAP (cross-check)

OVERPASS = "https://overpass-api.de/api/interpreter"

OSM_CATEGORY_MAP = {
    "plumber": ('craft', 'plumber'), "electrician": ('craft', 'electrician'),
    "roofer": ('craft', 'roofer'), "hvac": ('craft', 'hvac'),
    "painter": ('craft', 'painter'), "carpenter": ('craft', 'carpenter'),
    "landscaper": ('craft', 'gardener'), "cleaner": ('shop', 'dry_cleaning'),
    "locksmith": ('craft', 'locksmith'), "handyman": ('craft', 'handyman'),
}


def osm_lookup(name: str, lat: float | None, lon: float | None, radius_m: int = 1500) -> dict | None:
    """Find the same business in OSM near coordinates. Returns tags or None."""
    if lat is None or lon is None:
        return None
    q = (f'[out:json][timeout:25];'
         f'nwr["name"~"{re.escape(name[:40])}",i](around:{radius_m},{lat},{lon});'
         f'out center tags 5;')
    try:
        with _client(30) as c:
            r = c.post(OVERPASS, data={"data": q},
                       headers={"User-Agent": "leadstack/1.0 (createwithronit@gmail.com)"})
            if r.status_code != 200:
                return None
            els = r.json().get("elements", [])
    except Exception:
        return None
    if not els:
        return None
    return els[0].get("tags", {}) or None


# ============================================================ 3. WEBSITE CRAWL / ENRICH

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
BAD_EMAIL_DOMAINS = {
    "example.com", "sentry.io", "wixpress.com", "domain.com", "email.com",
    "yourdomain.com", "sentry-next.wixpress.com", "godaddy.com",
}
SOCIAL_HOSTS = {
    "facebook": r"facebook\.com", "instagram": r"instagram\.com",
    "linkedin": r"linkedin\.com", "twitter": r"(?:twitter|x)\.com",
    "youtube": r"youtube\.com", "tiktok": r"tiktok\.com",
    "yelp": r"yelp\.com", "bbb": r"bbb\.org", "nextdoor": r"nextdoor\.com",
}

CANDIDATE_PATHS = ["", "/contact", "/contact-us", "/about", "/about-us", "/team", "/our-team", "/staff", "/company"]

OWNER_HINT = re.compile(
    r"(owner|founder|president|ceo|proprietor|principal|managing\s+director|"
    r"general\s+manager|co-?owner|operator)", re.I)
PERSON = re.compile(r"\b([A-Z][a-z]{1,15}(?:\s+[A-Z]\.)?\s+[A-Z][a-z]{1,20})\b")

AI_WIDGET_HINTS = [
    (r"intercom|drift\.com|crisp\.chat|tidio|livechat|zendesk|tawk\.to|hubspot.*chat|botpress|voiceflow|chatbase|manychat", "chat_widget"),
    (r"openai|anthropic|claude|gpt-|gemini|perplexity", "llm_api_reference"),
    (r"application/ld\+json", "schema_jsonld"),
]


def fetch_page(url: str, timeout: float = 20.0) -> tuple[str, int, str]:
    try:
        with _client(timeout) as c:
            r = c.get(url)
            return r.text, r.status_code, str(r.url)
    except Exception as e:
        return "", 0, f"error:{type(e).__name__}"


def crawl_website(website: str, max_pages: int = 5) -> dict:
    """Crawl homepage + likely contact/about pages. Extract emails, phones, socials, owner names, schemas."""
    if not website:
        return {"ok": False, "reason": "no_website"}
    base = website if re.match(r"^https?://", website) else "https://" + website
    origin = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
    result: dict[str, Any] = {
        "ok": False, "final_url": base, "pages": [], "emails": set(), "phones": set(),
        "socials": {}, "owner_candidates": [], "team_candidates": [], "schema": [],
        "has_contact_form": False, "has_booking": False, "ai_hints": set(), "error": "",
        "text": "", "reviews": [],
    }
    visited: set[str] = set()
    for path in CANDIDATE_PATHS[:max_pages]:
        url = urljoin(origin + "/", path.lstrip("/"))
        if url in visited:
            continue
        visited.add(url)
        html, status, final = fetch_page(url)
        if status == 0:
            if path == "":
                result["error"] = final
            continue
        if status >= 400:
            continue
        result["ok"] = True
        result["final_url"] = final
        result["pages"].append({"url": final, "status": status, "bytes": len(html)})
        soup = BeautifulSoup(html, "lxml")
        text = soup.get_text(" ", strip=True)
        result["text"] = (result["text"] + " " + text)[:60000]
        for r in _web_reviews(soup):
            if r["text"][:80] not in {x["text"][:80] for x in result["reviews"]}:
                result["reviews"].append(r)

        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.lower().startswith("mailto:"):
                result["emails"].add(href.split(":", 1)[1].split("?")[0].strip().lower())
            elif href.lower().startswith("tel:"):
                result["phones"].add(href.split(":", 1)[1].strip())
            for name, pat in SOCIAL_HOSTS.items():
                if re.search(pat, href, re.I) and name not in result["socials"]:
                    result["socials"][name] = href if href.startswith("http") else urljoin(final, href)

        for e in EMAIL_RE.findall(html):
            e = e.lower().strip(".")
            dom = e.split("@")[-1]
            if dom in BAD_EMAIL_DOMAINS or dom.endswith((".png", ".jpg", ".gif", ".webp", ".svg")):
                continue
            if re.search(r"\.(png|jpe?g|gif|webp|svg|css|js)$", e):
                continue
            if valid_email(e):
                result["emails"].add(e)

        for m in re.finditer(r"\(?\b\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b", text):
            result["phones"].add(m.group(0))

        if soup.find("form") and re.search(r"contact|quote|estimate|book", text, re.I):
            result["has_contact_form"] = True
        if re.search(r"book\s*(now|online)|schedule\s*(now|a|your)|calendly|housecall|servicetitan|jobber", text, re.I):
            result["has_booking"] = True

        # owner / team extraction
        for el in soup.find_all(["p", "li", "div", "h2", "h3", "h4", "span"]):
            t = el.get_text(" ", strip=True)
            if not t or len(t) > 220:
                continue
            if OWNER_HINT.search(t):
                names = PERSON.findall(t)
                for n in names:
                    if len(n.split()) >= 2 and n not in result["owner_candidates"]:
                        result["owner_candidates"].append(n)
            if re.search(r"\b(team|our staff|meet the)\b", t, re.I):
                for n in PERSON.findall(t):
                    if len(n.split()) >= 2 and n not in result["team_candidates"]:
                        result["team_candidates"].append(n)

        for pat, tag in AI_WIDGET_HINTS:
            if re.search(pat, html, re.I):
                result["ai_hints"].add(tag)

        for s in soup.find_all("script", type="application/ld+json"):
            try:
                blob = json.loads(s.string or "{}")
            except Exception:
                continue
            result["schema"].append(blob)
            for item in (blob if isinstance(blob, list) else [blob]):
                if not isinstance(item, dict):
                    continue
                for key in ("founder", "owner", "employees", "employee", "author", "ceo"):
                    v = item.get(key)
                    for ent in (v if isinstance(v, list) else [v]):
                        nm = ent.get("name") if isinstance(ent, dict) else (ent if isinstance(ent, str) else "")
                        if nm and len(str(nm).split()) >= 2 and str(nm) not in result["owner_candidates"]:
                            result["owner_candidates"].append(str(nm)[:60])

    result["emails"] = sorted(result["emails"])[:15]
    result["phones"] = sorted(result["phones"])[:10]
    result["owner_candidates"] = result["owner_candidates"][:8]
    result["team_candidates"] = result["team_candidates"][:15]
    result["ai_hints"] = sorted(result["ai_hints"])
    return result


# ============================================================ 4. EMAIL VERIFY (free, DNS)

def domain_resolves(url: str) -> bool:
    """True if the domain has an A/AAAA/CNAME record. Free source #2 for the website field."""
    if not url:
        return False
    host = urlparse(url if "://" in url else "https://" + url).hostname or ""
    if not host:
        return False
    try:
        import dns.resolver
        for rtype in ("A", "AAAA", "CNAME"):
            try:
                if dns.resolver.resolve(host, rtype, lifetime=5):
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def verify_email(email: str) -> dict:
    """Syntax + MX + optional SMTP RCPT probe. Free, no API."""
    out = {"email": email, "syntax": False, "mx": False, "smtp": "unchecked", "deliverable": False}
    if not valid_email(email):
        return out
    out["syntax"] = True
    domain = email.split("@")[-1]
    try:
        import dns.resolver
        answers = dns.resolver.resolve(domain, "MX", lifetime=8)
        out["mx"] = len(answers) > 0
        out["mx_host"] = str(sorted(answers, key=lambda a: a.preference)[0].exchange).rstrip(".")
    except Exception:
        return out
    if not out["mx"]:
        return out
    # SMTP probe (best effort; many hosts greylist => 'unknown')
    import smtplib, socket
    try:
        with smtplib.SMTP(out["mx_host"], 25, timeout=10) as s:
            s.ehlo_or_helo_if_needed()
            code, _ = s.mail("verify@leadstack.local")
            if code >= 400:
                out["smtp"] = "blocked"
                return out
            code, resp = s.rcpt(email)
            if code in (250, 251):
                out["smtp"] = "accepted"
                out["deliverable"] = True
            elif code in (550, 551, 553):
                out["smtp"] = "rejected"
            else:
                out["smtp"] = f"code_{code}"
    except (socket.timeout, smtplib.SMTPException, OSError):
        out["smtp"] = "unknown"
    if out["smtp"] in ("unknown", "blocked"):
        out["deliverable"] = out["mx"]
    return out


# ============================================================ 5. SEARCH FALLBACK (DDG, no key)

def ddg_search(query: str, max_results: int = 10) -> list[dict]:
    try:
        from ddgs import DDGS
        res = DDGS().text(query, max_results=max_results)
        return [{"title": r.get("title", ""), "url": r.get("href") or r.get("url", ""), "snippet": r.get("body", "")} for r in (res or [])]
    except Exception:
        return []


def search_socials(name: str, city: str, state: str) -> dict[str, str]:
    """Find public Yelp / BBB / LinkedIn / Facebook / Instagram / Nextdoor profiles via search."""
    out: dict[str, str] = {}
    queries = [
        f"{name} {city} {state} linkedin yelp",
        f"{name} {city} {state} bbb facebook instagram",
    ]
    for q in queries:
        for h in ddg_search(q, max_results=10):
            u = h.get("url") or ""
            if not u.startswith("http"):
                continue
            for key, pat in SOCIAL_HOSTS.items():
                if key not in out and re.search(pat, u):
                    out[key] = u
                    break
        if len(out) >= 6:
            break
    return out


def find_website_via_search(name: str, city: str, state: str) -> str:
    hits = ddg_search(f'"{name}" {city} {state} official site', max_results=6)
    skip = ("yelp.com", "facebook.com", "bbb.org", "yellowpages.com", "mapquest", "thumbtack",
            "angi.com", "homeadvisor", "nextdoor", "indeed", "linkedin", "instagram", "tiktok",
            "youtube", "reddit", "porch.com", "houzz", "bing.com", "google.com")
    for h in hits:
        u = h["url"]
        if any(s in u for s in skip):
            continue
        if u:
            return u
    return ""

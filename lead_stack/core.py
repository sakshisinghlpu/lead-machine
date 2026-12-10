"""Core: config, schema, storage, normalization."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import phonenumbers
from rapidfuzz import fuzz
import tldextract
from email_validator import validate_email, EmailNotValidError

ROOT = Path(__file__).resolve().parent.parent
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
DB_PATH = DATA / "leads.db"
GMAPS_EXE = ROOT.parent / "google-maps-scraper" / "google-maps-scraper.exe"
LIGHTHOUSE = ROOT / "node_modules" / ".bin" / "lighthouse.cmd"
AUDIT_DIR = DATA / "audits"
AUDIT_DIR.mkdir(exist_ok=True)

Status = Literal["missing", "single", "verified", "conflict"]
FieldStatus = Literal["verified", "single-source", "conflict", "missing"]


def env(k: str, default: str = "") -> str:
    return os.environ.get(k, default).strip()


# ---------------------------------------------------------------- models

@dataclass
class Provenance:
    value: Any
    source: str           # google_maps | osm | website | directory | dns | manual
    source_url: str = ""
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    confidence: float = 0.5

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Lead:
    # required
    business_name: str = ""
    phone: str = ""
    owner_name: str = ""
    address: str = ""
    business_type: str = ""
    # location
    city: str = ""
    state: str = ""
    pincode: str = ""
    country: str = ""
    latitude: float | None = None
    longitude: float | None = None
    # contact
    website: str = ""
    emails: list[str] = field(default_factory=list)
    whatsapp: str = ""
    whatsapp_link: str = ""
    socials: dict[str, str] = field(default_factory=dict)
    google_maps_url: str = ""
    place_id: str = ""
    cid: str = ""
    # reputation
    rating: float | None = None
    review_count: int = 0
    latest_review_days: int | None = None
    team_members: list[str] = field(default_factory=list)
    reviews: list[dict] = field(default_factory=list)
    # audit
    audit: dict = field(default_factory=dict)
    # meta
    lead_id: str = ""
    dedupe_key: str = ""
    overall_confidence: float = 0.0
    field_status: dict[str, str] = field(default_factory=dict)
    provenance: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    verified: bool = False
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    updated_at: str = ""
    run_id: str = ""
    query: str = ""

    def as_dict(self) -> dict:
        return asdict(self)

    def compute_id(self) -> str:
        basis = (normalize_name(self.business_name) + "|" + normalize_phone(self.phone) + "|" + normalize_address(self.address))
        self.lead_id = hashlib.sha1(basis.encode()).hexdigest()[:16]
        return self.lead_id


# ---------------------------------------------------------------- normalization

NAME_NOISE = [
    r"\b(llc|inc|co|corp|corporation|company|ltd|limited|pllc|lp|llp|pc|pa|dba|the)\b",
    r"[^\w\s]",
]

ADDR_ABBR = {
    "street": "st", "avenue": "ave", "boulevard": "blvd", "drive": "dr", "road": "rd",
    "lane": "ln", "court": "ct", "place": "pl", "highway": "hwy", "parkway": "pkwy",
    "suite": "ste", "apartment": "apt", "north": "n", "south": "s", "east": "e",
    "west": "w", "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
}


def normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = re.sub(r"&", " and ", s)
    for pat in NAME_NOISE:
        s = re.sub(pat, " ", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def normalize_address(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\b(usa|united states|us)\b", "", s)
    for long, short in ADDR_ABBR.items():
        s = re.sub(rf"\b{long}\b", short, s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_phone(p: str, region: str = "US") -> str:
    """E.164 or empty."""
    if not p:
        return ""
    raw = re.sub(r"[^\d+]", "", str(p))
    if not raw:
        return ""
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    try:
        num = phonenumbers.parse(raw, region if not raw.startswith("+") else None)
        if phonenumbers.is_possible_number(num):
            return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        pass
    return ""


def phone_info(p: str, region: str = "US") -> dict:
    out = {"e164": "", "valid": False, "line_type": "", "region": "", "whatsapp_link": ""}
    try:
        num = phonenumbers.parse(re.sub(r"[^\d+]", "", p or ""), region)
        if not phonenumbers.is_possible_number(num):
            return out
        out["e164"] = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
        out["valid"] = phonenumbers.is_valid_number(num)
        lt = phonenumbers.number_type(num)
        out["line_type"] = {
            phonenumbers.PhoneNumberType.MOBILE: "mobile",
            phonenumbers.PhoneNumberType.FIXED_LINE: "landline",
            phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE: "fixed_or_mobile",
            phonenumbers.PhoneNumberType.TOLL_FREE: "toll_free",
            phonenumbers.PhoneNumberType.VOIP: "voip",
            phonenumbers.PhoneNumberType.PREMIUM_RATE: "premium",
        }.get(lt, "other")
        out["region"] = phonenumbers.region_code_for_number(num) or ""
        if out["e164"]:
            out["whatsapp_link"] = "https://wa.me/" + out["e164"].lstrip("+")
    except phonenumbers.NumberParseException:
        pass
    return out


def norm_domain(url: str) -> str:
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    ext = tldextract.extract(url)
    return ".".join(x for x in [ext.domain, ext.suffix] if x)


def valid_email(e: str) -> bool:
    try:
        validate_email(e, check_deliverability=False)
        return True
    except EmailNotValidError:
        return False


def similarity(a: str, b: str) -> float:
    return fuzz.token_set_ratio(normalize_name(a), normalize_name(b)) / 100.0


def address_similarity(a: str, b: str) -> float:
    return fuzz.token_set_ratio(normalize_address(a), normalize_address(b)) / 100.0


# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
  lead_id TEXT PRIMARY KEY,
  business_name TEXT, phone TEXT, owner_name TEXT, address TEXT, business_type TEXT,
  city TEXT, state TEXT, pincode TEXT, country TEXT,
  website TEXT, emails TEXT, whatsapp TEXT, whatsapp_link TEXT,
  rating REAL, review_count INTEGER, latest_review_days INTEGER,
  google_maps_url TEXT, place_id TEXT, cid TEXT,
  payload TEXT NOT NULL,
  overall_confidence REAL, verified INTEGER,
  run_id TEXT, query TEXT,
  created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_lead_name ON leads(business_name);
CREATE INDEX IF NOT EXISTS idx_lead_phone ON leads(phone);
CREATE INDEX IF NOT EXISTS idx_lead_domain ON leads(website);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, query TEXT, started_at TEXT, finished_at TEXT,
  stats TEXT, status TEXT
);

CREATE TABLE IF NOT EXISTS audits (
  lead_id TEXT, url TEXT, created_at TEXT, scores TEXT, findings TEXT,
  PRIMARY KEY (lead_id)
);
"""


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert_lead(conn: sqlite3.Connection, lead: Lead) -> bool:
    """Returns True if inserted, False if duplicate skipped."""
    lead.compute_id()
    lead.dedupe_key = lead.lead_id
    lead.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    row = conn.execute(
        "SELECT lead_id, phone, city FROM leads WHERE lead_id=? "
        "OR (phone!='' AND phone=? AND lower(coalesce(city,''))=lower(?))",
        (lead.lead_id, lead.phone, lead.city or ""),
    ).fetchone()
    if row:
        return False
    # domain-level duplicate check — same domain, same city, near-identical name only
    # (keeps chains/franchises separate per location)
    dom = norm_domain(lead.website)
    if dom:
        for r in conn.execute(
            "SELECT business_name, city, website FROM leads WHERE website != ''"
        ).fetchall():
            if norm_domain(r["website"]) != dom:
                continue
            same_city = (r["city"] or "").strip().lower() == (lead.city or "").strip().lower()
            if same_city and similarity(r["business_name"] or "", lead.business_name) >= 0.9:
                return False
    conn.execute(
        """INSERT INTO leads (lead_id,business_name,phone,owner_name,address,business_type,city,state,
        pincode,country,website,emails,whatsapp,whatsapp_link,rating,review_count,latest_review_days,
        google_maps_url,place_id,cid,payload,overall_confidence,verified,run_id,query,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            lead.lead_id, lead.business_name, lead.phone, lead.owner_name, lead.address,
            lead.business_type, lead.city, lead.state, lead.pincode, lead.country,
            lead.website, json.dumps(lead.emails), lead.whatsapp, lead.whatsapp_link,
            lead.rating, lead.review_count, lead.latest_review_days,
            lead.google_maps_url, lead.place_id, lead.cid,
            json.dumps(lead.as_dict(), ensure_ascii=False),
            lead.overall_confidence, int(lead.verified), lead.run_id, lead.query,
            lead.created_at, lead.updated_at,
        ),
    )
    conn.commit()
    return True


def save_audit(conn, lead_id: str, url: str, scores: dict, findings: dict):
    conn.execute(
        "INSERT OR REPLACE INTO audits (lead_id,url,created_at,scores,findings) VALUES (?,?,?,?,?)",
        (lead_id, url, datetime.now(timezone.utc).isoformat(timespec="seconds"),
         json.dumps(scores), json.dumps(findings, ensure_ascii=False)),
    )
    conn.commit()


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("run_%Y%m%d_%H%M%S")


def is_recent(days: int | None, max_days: int = 250) -> bool:
    return days is not None and days <= max_days

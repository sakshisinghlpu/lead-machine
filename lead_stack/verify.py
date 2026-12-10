"""Cross-source verification engine. 2-3 independent sources required."""
from __future__ import annotations

from typing import Any

from rapidfuzz import fuzz

from .core import (
    Lead, Provenance, address_similarity, normalize_address, normalize_name,
    normalize_phone, phone_info, similarity,
)
from .sources import crawl_website, domain_resolves, merge_reviews, osm_lookup, search_socials, verify_email, yelp_reviews

MIN_SOURCES_PER_FIELD = 2
FUZZY_NAME_OK = 0.82
FUZZY_ADDR_OK = 0.72


class Verifier:
    """Enriches a lead from website + OSM + email/phone checks, then scores every field."""

    def __init__(self, lead: Lead, *, do_osm: bool = True, do_website: bool = True,
                 do_email_smtp: bool = True, do_social_search: bool = True,
                 base_source: str = "google_maps"):
        self.lead = lead
        self.do_osm = do_osm
        self.do_website = do_website
        self.do_email_smtp = do_email_smtp
        self.do_social_search = do_social_search
        self.base_source = base_source
        self.crawled: dict = {}

    # ---------------------------------------------------------- helpers
    def _prov(self, field_name: str, value: Any, source: str, url: str = "", conf: float = 0.7):
        d = Provenance(value=value, source=source, source_url=url, confidence=conf).as_dict()
        d["field"] = field_name
        self.lead.provenance.append(d)

    def _agreement(self, field_name: str) -> str:
        """Group provenance entries for a field and score agreement."""
        vals = [p for p in self.lead.provenance if p.get("field") == field_name]
        sources = {p["source"] for p in vals}
        if not vals:
            return "missing"
        return "verified" if len(sources) >= MIN_SOURCES_PER_FIELD else "single-source"

    # ---------------------------------------------------------- main
    def run(self) -> Lead:
        lead = self.lead
        sources_seen = ["google_maps"]

        # A) Website crawl (independent source #2)
        if self.do_website and lead.website:
            self.crawled = crawl_website(lead.website)
            c = self.crawled
            if c.get("ok"):
                sources_seen.append("website")
                # emails from site
                for e in c["emails"]:
                    if e not in lead.emails:
                        lead.emails.append(e)
                # phones from site -> cross-check
                site_phones = [normalize_phone(p) for p in c["phones"]]
                site_phones = [p for p in site_phones if p]
                if lead.phone and lead.phone in site_phones:
                    self._prov("phone", lead.phone, "website", c.get("final_url", ""), 0.9)
                # name echo — most of the distinctive name tokens must appear on the site
                if lead.business_name and c.get("text"):
                    page_text = c["text"].lower()
                    ntoks = [t for t in normalize_name(lead.business_name).split() if len(t) > 2]
                    if ntoks and sum(1 for t in ntoks if t in page_text) / len(ntoks) >= 0.6:
                        self._prov("business_name", lead.business_name, "website", c.get("final_url", ""), 0.85)
                # address echo — street number + street name must appear on the site
                if lead.address and c.get("text"):
                    page_text = c["text"].lower()
                    toks = [t for t in normalize_address(lead.address).split() if len(t) > 2]
                    hits = sum(1 for t in toks[:5] if t in page_text)
                    if toks and hits >= 2:
                        self._prov("address", lead.address, "website", c.get("final_url", ""), 0.8)
                # owner names
                if c["owner_candidates"]:
                    lead.owner_name = lead.owner_name or c["owner_candidates"][0]
                    self._prov("owner_name", c["owner_candidates"][0], "website", c.get("final_url", ""), 0.75)
                if c["team_candidates"]:
                    merged = list(dict.fromkeys(list(lead.team_members) + c["team_candidates"]))
                    lead.team_members = merged
                lead.socials.update({k: v for k, v in c["socials"].items() if k not in lead.socials})

        # A2) Social / directory profiles via search (Yelp, BBB, LinkedIn, ...)
        if self.do_social_search and len(lead.socials) < 6 and lead.business_name:
            try:
                found = search_socials(lead.business_name, lead.city, lead.state)
                for k, v in found.items():
                    lead.socials.setdefault(k, v)
            except Exception:
                pass

        # A3) Reviews: Google (from discovery) + website testimonials + Yelp
        site_reviews = self.crawled.get("reviews", []) if self.crawled else []
        yelp_url = lead.socials.get("yelp", "")
        lead.reviews = merge_reviews(
            lead.reviews or [],
            site_reviews,
            yelp_reviews(yelp_url) if yelp_url else [],
            limit=14,
        )

        # B) OSM cross-check (independent source #3)
        if self.do_osm and lead.latitude is not None:
            tags = osm_lookup(lead.business_name, lead.latitude, lead.longitude)
            if tags:
                sources_seen.append("osm")
                other_name = tags.get("name", "")
                if other_name and similarity(lead.business_name, other_name) >= FUZZY_NAME_OK:
                    self._prov("business_name", other_name, "osm",
                               f"https://www.openstreetmap.org/", 0.85)
                osm_phone = normalize_phone(tags.get("phone") or tags.get("contact:phone") or "")
                if osm_phone and osm_phone == lead.phone:
                    self._prov("phone", osm_phone, "osm", "https://www.openstreetmap.org/", 0.9)
                osm_addr = " ".join(filter(None, [
                    tags.get("addr:housenumber"), tags.get("addr:street"),
                    tags.get("addr:city"), tags.get("addr:postcode")]))
                if osm_addr and address_similarity(lead.address, osm_addr) >= FUZZY_ADDR_OK:
                    self._prov("address", osm_addr, "osm", "https://www.openstreetmap.org/", 0.8)
                if tags.get("addr:city") and not lead.city:
                    lead.city = tags["addr:city"]
                if tags.get("addr:postcode") and not lead.pincode:
                    lead.pincode = tags["addr:postcode"]
                if tags.get("addr:state") and not lead.state:
                    lead.state = tags["addr:state"]

        # C) Email verification (source: dns)
        verified_emails = []
        for e in list(dict.fromkeys(lead.emails))[:6]:
            info = verify_email(e) if self.do_email_smtp else {"email": e, "deliverable": True}
            if info.get("mx"):
                self._prov("emails", e, "dns", "", 0.85 if info.get("deliverable") else 0.6)
                if info.get("deliverable"):
                    verified_emails.append(e)
        if verified_emails:
            lead.emails = verified_emails[:6]

        # D) Website DNS resolves (independent source for the website field)
        if lead.website and domain_resolves(lead.website):
            self._prov("website", lead.website, "dns", lead.website, 0.85)

        # E) Phone verification (source: phonenumbers carrier data)
        pi = phone_info(lead.phone, lead.country or "US")
        if pi["valid"]:
            self._prov("phone", pi["e164"], "carrier_metadata", "", 0.95)
            if pi["whatsapp_link"]:
                lead.whatsapp = pi["e164"]
                lead.whatsapp_link = pi["whatsapp_link"]
                lead.field_status["whatsapp"] = "verified" if pi["line_type"] in ("mobile", "fixed_or_mobile") else "single-source"

        # F) Score every field
        self._score_fields(sources_seen)
        return lead

    # ---------------------------------------------------------- scoring
    def _score_fields(self, sources_seen: list[str]):
        lead = self.lead
        required = ["business_name", "phone", "owner_name", "address", "business_type"]
        optional = ["emails", "website", "city", "state", "pincode", "rating", "review_count"]

        # base: google maps supplied these
        for f in required + optional:
            v = getattr(lead, f, None)
            if f in ("emails",):
                v = "; ".join(lead.emails)
            if v:
                self._prov(f, v, self.base_source, lead.google_maps_url, 0.8)

        # dedupe provenance
        seen = set()
        uniq = []
        for p in lead.provenance:
            k = (p.get("field"), str(p.get("source")), str(p.get("value")))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(p)
        lead.provenance = uniq

        status = {}
        for f in required + optional:
            srcs = {p["source"] for p in lead.provenance if p.get("field") == f}
            has = bool(getattr(lead, f, None)) or (f == "emails" and lead.emails)
            if not has:
                status[f] = "missing"
            elif len(srcs) >= MIN_SOURCES_PER_FIELD:
                status[f] = "verified"
            else:
                status[f] = "single-source"

        # conflicts: same field, materially different values from different sources
        conflicts = []
        by_field: dict[str, list[dict]] = {}
        for p in lead.provenance:
            by_field.setdefault(p.get("field", ""), []).append(p)
        for f, entries in by_field.items():
            if f in ("business_name", "address") and len(entries) > 1:
                vals = [str(e["value"]) for e in entries]
                for i in range(len(vals)):
                    for j in range(i + 1, len(vals)):
                        sim = similarity(vals[i], vals[j]) if f == "business_name" else address_similarity(vals[i], vals[j])
                        if sim < (FUZZY_NAME_OK if f == "business_name" else FUZZY_ADDR_OK):
                            conflicts.append({"field": f, "a": vals[i], "b": vals[j], "similarity": round(sim, 2)})
        lead.conflicts = conflicts
        if conflicts:
            for c in conflicts:
                status[c["field"]] = "conflict"

        lead.field_status = status

        # overall confidence
        weights = {"business_name": 25, "phone": 25, "address": 20, "business_type": 10,
                   "owner_name": 15, "emails": 10, "website": 5}
        total_w = sum(weights.values())
        score = 0.0
        for f, w in weights.items():
            st = status.get(f, "missing")
            score += w * {"verified": 1.0, "single-source": 0.55, "conflict": 0.25, "missing": 0.0}[st]
        lead.overall_confidence = round(score / total_w, 3)

        # verified only if all 50% required fields are at least single-source and
        # at least 3 of 5 required are verified, and no hard conflicts on name/phone
        req_ok = all(status.get(f) in ("verified", "single-source") for f in required)
        req_verified = sum(1 for f in required if status.get(f) == "verified")
        hard_conflict = any(c["field"] in ("business_name", "address") for c in conflicts)
        lead.verified = bool(req_ok and req_verified >= 3 and not hard_conflict)
        if lead.verified:
            lead.field_status["__lead__"] = "verified"

"""Website audit: performance, mobile, network/console errors, AI readiness."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from .core import AUDIT_DIR, LIGHTHOUSE

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

AI_CHAT_SIGS = {
    "intercom": "Intercom", "drift": "Drift", "crisp": "Crisp",
    "tidio": "Tidio", "livechat": "LiveChat", "zendesk": "Zendesk",
    "tawk": "Tawk.to", "hubspot": "HubSpot Chat", "botpress": "Botpress",
    "voiceflow": "Voiceflow", "chatbase": "Chatbase", "manychat": "ManyChat",
    "chatgpt": "ChatGPT widget", "openai": "OpenAI API",
    "anthropic": "Anthropic/Claude", "claude": "Claude", "gemini": "Gemini",
    "perplexity": "Perplexity",
}


def _get(url: str, timeout: float = 15.0) -> tuple[int, str, dict]:
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": UA}) as c:
            r = c.get(url)
            return r.status_code, r.text, dict(r.headers)
    except Exception as e:
        return 0, "", {"error": type(e).__name__}


def run_lighthouse(url: str, strategy: str = "mobile", timeout: int = 150) -> dict:
    """Run local Lighthouse CLI. strategy: mobile|desktop."""
    out_file = AUDIT_DIR / f"lh_{abs(hash(url+strategy)) % 10**10}.json"
    flags = "--headless --no-sandbox --disable-gpu"
    if strategy == "desktop":
        flags += ' --window-size=1350,940'
    cmd = [
        str(LIGHTHOUSE), url,
        "--quiet", "--output=json", f"--output-path={out_file}",
        "--only-categories=performance,accessibility,best-practices,seo",
        f"--chrome-flags={flags}",
        "--throttling-method=simulate",
    ]
    if strategy == "desktop":
        cmd.append("--preset=desktop")
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    except Exception as e:
        return {"ok": False, "error": type(e).__name__, "strategy": strategy}
    if not out_file.exists():
        return {"ok": False, "error": "no_output", "strategy": strategy}
    try:
        d = json.loads(out_file.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "error": "bad_json", "strategy": strategy}
    finally:
        out_file.unlink(missing_ok=True)

    def cat(k):
        v = d.get("categories", {}).get(k)
        return round(v["score"] * 100) if v and v.get("score") is not None else None

    audits = d.get("audits", {})
    metrics = {}
    for k in ("first-contentful-paint", "largest-contentful-paint", "total-blocking-time",
              "cumulative-layout-shift", "speed-index", "interactive",
              "server-response-time", "total-byte-weight", "unused-javascript"):
        a = audits.get(k)
        if a:
            metrics[k] = a.get("displayValue") or a.get("numericValue")

    failed = []
    for k, a in audits.items():
        if a.get("score") is not None and a["score"] < 0.9 and a.get("scoreDisplayMode") in ("binary", "numeric"):
            if a.get("details", {}).get("type") in ("opportunity", "table"):
                failed.append({"id": k, "title": a.get("title"), "score": a.get("score")})
    return {
        "ok": True, "strategy": strategy,
        "scores": {"performance": cat("performance"), "accessibility": cat("accessibility"),
                   "best_practices": cat("best-practices"), "seo": cat("seo")},
        "metrics": metrics, "opportunities": failed[:12],
        "final_url": d.get("finalDisplayedUrl") or url,
    }


PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


def pagespeed(url: str, strategy: str = "mobile", timeout: float = 90.0) -> dict:
    """Google PageSpeed Insights API (free key via PAGESPEED_API_KEY). Same shape as run_lighthouse."""
    import os
    key = os.environ.get("PAGESPEED_API_KEY", "").strip()
    params = {"url": url, "strategy": strategy}
    if key:
        params["key"] = key
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as c:
            r = c.get(PSI_ENDPOINT, params=params)
        if r.status_code != 200:
            return {"ok": False, "error": f"http_{r.status_code}", "strategy": strategy, "source": "psi"}
        d = r.json()
    except Exception as e:
        return {"ok": False, "error": type(e).__name__, "strategy": strategy, "source": "psi"}
    lr = d.get("lighthouseResult") or {}
    cats = lr.get("categories") or {}

    def cat(k):
        v = cats.get(k)
        return round(v["score"] * 100) if v and v.get("score") is not None else None

    audits = lr.get("audits") or {}
    metrics = {}
    for k in ("first-contentful-paint", "largest-contentful-paint", "total-blocking-time",
              "cumulative-layout-shift", "speed-index", "interactive",
              "server-response-time", "total-byte-weight"):
        a = audits.get(k)
        if a:
            metrics[k] = a.get("displayValue") or a.get("numericValue")
    failed = []
    for k, a in audits.items():
        if a.get("score") is not None and a["score"] < 0.9 and a.get("scoreDisplayMode") in ("binary", "numeric"):
            if a.get("details", {}).get("type") in ("opportunity", "table"):
                failed.append({"id": k, "title": a.get("title"), "score": a.get("score")})
    return {
        "ok": True, "strategy": strategy, "source": "psi",
        "scores": {"performance": cat("performance"), "accessibility": cat("accessibility"),
                   "best_practices": cat("best-practices"), "seo": cat("seo")},
        "metrics": metrics, "opportunities": failed[:12],
        "final_url": lr.get("finalDisplayedUrl") or url,
    }


def playwright_deep_check(url: str) -> dict:
    """Headless browse: console errors, failed requests, viewport, mobile usability, screenshots."""
    out = {"ok": False, "console_errors": [], "failed_requests": [], "mobile": {}, "screenshot": "", "error": ""}
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        out["error"] = f"playwright_missing:{type(e).__name__}"
        return out
    shot = AUDIT_DIR / f"shot_{abs(hash(url)) % 10**10}.png"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
            ctx = browser.new_context(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                device_scale_factor=2,
                user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            )
            page = ctx.new_page()
            errors, failed = [], []
            page.on("console", lambda m: errors.append(m.text[:300]) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)[:300]))
            page.on("requestfailed", lambda r: failed.append({"url": r.url[:200], "reason": (r.failure or "")[:120]}))

            resp = page.goto(url, timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            status = resp.status if resp else 0
            title = page.title()
            vw = page.evaluate("() => ({inner: window.innerWidth, docScroll: document.documentElement.scrollWidth})")
            meta = page.evaluate("() => {const m=document.querySelector('meta[name=viewport]'); return m?m.content:null}")
            tap = page.evaluate("""() => {
              let small=0, total=0;
              document.querySelectorAll('a,button,input,[role=button]').forEach(el=>{
                const r=el.getBoundingClientRect();
                if(r.width>0&&r.height>0){total++; if(r.width<44||r.height<44) small++;}
              });
              return {total, small};
            }""")
            page.screenshot(path=str(shot), full_page=False)
            browser.close()
            out.update({
                "ok": True, "status": status, "title": title,
                "console_errors": errors[:20], "failed_requests": failed[:20],
                "mobile": {
                    "viewport_meta": meta,
                    "has_viewport_meta": bool(meta and "width=device-width" in meta),
                    "horizontal_overflow": vw["docScroll"] > vw["inner"] + 8,
                    "doc_width": vw["docScroll"], "viewport_width": vw["inner"],
                    "tap_targets_total": tap["total"], "tap_targets_small": tap["small"],
                },
                "screenshot": str(shot),
            })
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return out


def ai_readiness(base_url: str, html: str | None = None) -> dict:
    """Check llms.txt, robots.txt, JSON-LD, semantic content, AI chat widgets."""
    from urllib.parse import urlparse
    parsed = urlparse(base_url if "://" in base_url else "https://" + base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    out = {"checks": {}, "score": 0, "signals": []}

    def check(name, ok, detail=""):
        out["checks"][name] = {"pass": bool(ok), "detail": detail}

    st, body, _ = _get(origin + "/llms.txt")
    check("llms_txt", st == 200 and len(body) > 20, f"HTTP {st}" if st else "unreachable")

    st, body, _ = _get(origin + "/robots.txt")
    robots_ok = st == 200
    ai_bots_blocked = bool(robots_ok and re.search(r"GPTBot|ClaudeBot|PerplexityBot|CCBot", body, re.I) and re.search(r"Disallow:\s*/", body))
    check("robots_txt", robots_ok, "blocks AI crawlers" if ai_bots_blocked else "open")

    if html is None:
        st, html, _ = _get(base_url if "://" in base_url else "https://" + base_url)
    soup = BeautifulSoup(html or "", "lxml")

    ld = soup.find_all("script", type="application/ld+json")
    schema_types = []
    for s in ld:
        try:
            d = json.loads(s.string or "{}")
            for item in (d if isinstance(d, list) else [d]):
                if isinstance(item, dict):
                    schema_types.append(item.get("@type", ""))
        except Exception:
            pass
    check("schema_jsonld", len(ld) > 0, ", ".join(str(t) for t in schema_types[:5]))

    check("semantic_headings", len(soup.find_all(["h1", "h2"])) >= 2, f"{len(soup.find_all('h1'))} h1")
    check("meta_description", bool(soup.find("meta", attrs={"name": "description"})), "")
    check("open_graph", bool(soup.find("meta", property="og:title")), "")

    text = soup.get_text(" ", strip=True)
    check("content_depth", len(text) > 800, f"{len(text)} chars")

    hits = [label for key, label in AI_CHAT_SIGS.items() if re.search(key, html or "", re.I)]
    check("ai_chat_widget", len(hits) > 0, ", ".join(hits[:4]))
    out["signals"] = hits

    checks = out["checks"]
    weights = {"llms_txt": 15, "robots_txt": 10, "schema_jsonld": 20, "semantic_headings": 10,
               "meta_description": 10, "open_graph": 5, "content_depth": 15, "ai_chat_widget": 15}
    out["score"] = round(sum(weights[k] for k, v in checks.items() if v["pass"]) / sum(weights.values()) * 100)
    return out


def audit_website(url: str, *, skip_lighthouse: bool = False) -> dict:
    """Full audit → scores + findings."""
    if not url:
        return {"ok": False, "reason": "no_website", "scores": {}, "findings": {"note": "No website — lead flagged as no-website."}}
    url = url if re.match(r"^https?://", url) else "https://" + url
    result: dict = {"ok": True, "url": url, "audited_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "scores": {}, "findings": {}, "ai_readiness": {}}

    st, html, headers = _get(url)
    result["findings"]["reachable"] = st == 200
    result["findings"]["status"] = st
    result["findings"]["https"] = url.startswith("https://")
    result["findings"]["server"] = headers.get("server", "")

    if not skip_lighthouse:
        result["lighthouse_mobile"] = run_lighthouse(url, "mobile")
        result["lighthouse_desktop"] = run_lighthouse(url, "desktop")
        lm = result["lighthouse_mobile"].get("scores", {})
        ld = result["lighthouse_desktop"].get("scores", {})
        result["scores"] = {
            "mobile_performance": lm.get("performance"),
            "mobile_accessibility": lm.get("accessibility"),
            "mobile_seo": lm.get("seo"),
            "mobile_best_practices": lm.get("best_practices"),
            "desktop_performance": ld.get("performance"),
            "desktop_accessibility": ld.get("accessibility"),
            "desktop_seo": ld.get("seo"),
            "desktop_best_practices": ld.get("best_practices"),
        }
        result["findings"]["mobile_metrics"] = result["lighthouse_mobile"].get("metrics", {})
        result["findings"]["opportunities"] = result["lighthouse_mobile"].get("opportunities", [])

    # PageSpeed Insights API (optional free key: PAGESPEED_API_KEY)
    if os.environ.get("PAGESPEED_API_KEY"):
        result["psi_mobile"] = pagespeed(url, "mobile")
        result["psi_desktop"] = pagespeed(url, "desktop")
        pm, pd = result["psi_mobile"].get("scores", {}), result["psi_desktop"].get("scores", {})
        result["scores"].update({
            "psi_mobile_performance": pm.get("performance"),
            "psi_mobile_accessibility": pm.get("accessibility"),
            "psi_mobile_seo": pm.get("seo"),
            "psi_desktop_performance": pd.get("performance"),
            "psi_desktop_accessibility": pd.get("accessibility"),
            "psi_desktop_seo": pd.get("seo"),
        })

    result["playwright"] = playwright_deep_check(url)
    if result["playwright"].get("ok"):
        result["findings"]["console_errors"] = result["playwright"]["console_errors"]
        result["findings"]["failed_requests"] = result["playwright"]["failed_requests"]
        result["findings"]["mobile"] = result["playwright"]["mobile"]
        result["findings"]["screenshot"] = result["playwright"]["screenshot"]

    result["ai_readiness"] = ai_readiness(url, html)
    result["scores"]["ai_readiness"] = result["ai_readiness"]["score"]

    # overall grade
    vals = [v for k, v in result["scores"].items() if isinstance(v, (int, float))]
    result["scores"]["overall"] = round(sum(vals) / len(vals)) if vals else 0

    # verdict buckets
    issues = []
    lm = result["scores"].get("mobile_performance") or 0
    if lm < 50:
        issues.append("slow_mobile")
    if not result["findings"].get("https"):
        issues.append("no_https")
    if result["findings"].get("status") != 200:
        issues.append("unreachable")
    mob = result["findings"].get("mobile", {})
    if mob.get("horizontal_overflow"):
        issues.append("mobile_overflow")
    if mob.get("tap_targets_small", 0) > 3:
        issues.append("tiny_tap_targets")
    if result["findings"].get("console_errors"):
        issues.append("js_errors")
    if result["findings"].get("failed_requests"):
        issues.append("broken_requests")
    if result["ai_readiness"].get("score", 0) < 50:
        issues.append("ai_unready")
    result["issues"] = issues
    result["verdict"] = "good" if result["scores"]["overall"] >= 50 and not issues else "needs_work"
    return result

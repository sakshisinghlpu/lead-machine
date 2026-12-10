# Lead Machine

Free / open-source B2B lead engine. Finds home-services businesses, cross-verifies every field across 2–3 independent sources, audits each website, exports to CSV / XLSX / Google Sheets.

**100% free to run.** No paid API is required. Optional free Google Cloud key unlocks richer data.

---

## What it does

```
query ("plumber in Atlanta, Georgia")
        │
        ├─ 1. DISCOVER   google-maps-scraper.exe (local, free)
        │                 └ filter: active only + last review < 250 days
        │                 └ no website? → DuckDuckGo search finds one
        │
        ├─ 2. ENRICH     website crawl: emails, phones, owner/team names,
        │                 socials, booking form, schema.org
        │
        ├─ 3. VERIFY     source #1 Google Maps
        │                 source #2 Website (phone/address/name match)
        │                 source #3 OpenStreetMap (free Overpass API)
        │                 source #4 DNS/SMTP (email deliverability)
        │                 source #5 carrier metadata (phone validity, WhatsApp)
        │                 → per-field status: verified / single-source / conflict / missing
        │
        ├─ 4. AUDIT      Lighthouse mobile + desktop (separate scores)
        │                 Playwright: console errors, failed requests, viewport,
        │                 horizontal overflow, tap-target size, screenshot
        │                 AI readiness: llms.txt, robots, JSON-LD, chat widgets
        │
        └─ 5. STORE      SQLite (dedupes on place_id + phone + domain)
                         CSV / XLSX / Google Sheets / REST API
```

## Fields

**Required (50%)** — business name · phone · owner name · address · business type
**Rest** — city, state, pincode, country, website, emails, WhatsApp link, rating, review count, last-review age, up to 12 mined reviews, Google Maps URL, place_id, cid, lat/lng, team members, social/directory links, full audit scores.

Businesses **without a website** are stored and exported with `website_status = no website`. Chains and franchises are kept once per location, never merged.

Every field carries **provenance**: which source, when, confidence. Conflicts are never overwritten — both values are kept (question 22).

---

## Install

Already installed in this repo. To reinstall on another machine:

```powershell
cd lead-stack
uv venv .venv --python 3.13
uv pip install --python .venv\Scripts\python.exe -e .
.venv\Scripts\python.exe -m playwright install chromium
npm install lighthouse @playwright/mcp axe-core
```

Requirements: Python 3.11+, Node 18+, the `google-maps-scraper.exe` in `../google-maps-scraper/`.

## Use

```powershell
# check everything is wired
.\.venv\Scripts\python.exe -m lead_stack.cli doctor

# one query
.\.venv\Scripts\python.exe -m lead_stack.cli run "plumber in Austin, Texas" --max 25

# fast mode (skip Lighthouse, ~5x quicker)
.\.venv\Scripts\python.exe -m lead_stack.cli run "roofer in Denver, Colorado" --max 25 --fast

# single business lookup
.\.venv\Scripts\python.exe -m lead_stack.cli lookup "Royal Flush Plumbing Doraville GA"

# bulk from file (one query per line)
.\.venv\Scripts\python.exe -m lead_stack.cli bulk queries.txt

# bulk import businesses from a CSV (name,phone,website,address,city,state,type)
.\.venv\Scripts\python.exe -m lead_stack.cli import-csv sample-input.csv

# re-verify anything older than 30 days
.\.venv\Scripts\python.exe -m lead_stack.cli refresh --days 30

# list + export
.\.venv\Scripts\python.exe -m lead_stack.cli ls --verified
.\.venv\Scripts\python.exe -m lead_stack.cli export --format csv --verified
.\.venv\Scripts\python.exe -m lead_stack.cli export --format xlsx

# web UI  → http://127.0.0.1:8777
.\.venv\Scripts\python.exe -m lead_stack.cli serve
```

Or double-click `start.ps1`.

## Web UI

`http://127.0.0.1:8777`

- run form with live progress log
- sortable lead table with confidence + audit badges
- lead detail: all fields, per-field verification status, provenance trail, conflicts, mobile screenshot, console errors, Lighthouse opportunities
- one-click CSV / XLSX export
- REST API at `/docs`

## Google Sheets export

Free — Google Cloud service accounts cost nothing.

1. https://console.cloud.google.com → create project (free)
2. Enable **Google Sheets API**
3. IAM → Service Accounts → create → Keys → **Add key → JSON** → download
4. Open your Sheet → **Share** → paste the service-account email → Editor
5. Copy the sheet ID from its URL (`/d/<THIS>/edit`)

```powershell
$env:LEAD_SHEET_ID="1AbC..."
$env:GOOGLE_SERVICE_ACCOUNT_JSON="C:\path\to\service-account.json"
.\.venv\Scripts\python.exe -m lead_stack.cli export --format sheets
```

Duplicates are checked against what's already in the database before insert, so re-running never double-adds (question 35).

## Free upgrades (optional, $0)

| Need | Free option | Key required |
|---|---|---|
| Richer business data | Google Places API — 10k free calls/mo | Yes, free |
| PageSpeed Insights API (mobile + desktop) | 25k calls/day free | Yes, free |
| Google SERP results | Serper.dev — 2,500 free queries | Yes, free, no card |
| Web search fallback | DuckDuckGo (`ddgs`) — **already active** | No |
| Page scraping | Firecrawl MCP keyless — **already active** | No |
| POI cross-check | OpenStreetMap Overpass — **already active** | No |
| Email verification | own DNS/SMTP (built in) / Reacher self-host (MIT) | No |
| Hosting | Cloudflare Workers / Render free / Oracle Always Free VM | No |

Google Cloud free tier: Places API (New) gives 10,000 free calls/month — enough for ~330 businesses × 30 fields.

## Background / always-on (question 29)

**Option A — Oracle Cloud Always Free VM** (best: free forever, real VM, survives your PC being off)
- 4 ARM cores / 24 GB RAM / 200 GB — free indefinitely
- Run `serve` there, open the port, use from any device

**Option B — Windows Task Scheduler** (stays local)
```powershell
schtasks /create /tn "LeadMachine" /tr "powershell -File X:\...\lead-stack\run-daily.ps1" /sc daily /st 07:00
```

**Option C — Cloudflare Workers + D1** (free tier, serverless, no VM)

## Legal / compliance notes

- Google prohibits scraping Search/Maps. The local scraper is a **pilot/fallback**; for production at 40/day use the free Places API (10k calls/mo) + Serper free tier.
- Phone/WhatsApp: validation uses carrier metadata only. Bulk WhatsApp existence probing violates Meta ToS and risks bans — **don't do it on your outreach number**.
- Owner names come only from public sources (website team page, Maps owner field, OSM `operator`). No private data.
- Data retention: purge or re-verify after 30 days (`question 23`). Add `--purge-after` when scheduling.
- Cold outreach in the US: CAN-SPAM applies (accurate sender, opt-out). Keep a do-not-contact list before export.

## Files

```
lead-stack/
├─ lead_stack/
│  ├─ core.py      config, Lead schema, SQLite, normalization
│  ├─ sources.py   maps scraper, OSM, website crawl, email verify, DDG
│  ├─ verify.py    cross-source verification + confidence scoring
│  ├─ audit.py     Lighthouse + Playwright + AI readiness
│  ├─ pipeline.py  orchestration + CSV/XLSX/Sheets export
│  ├─ cli.py       typer CLI
│  └─ web/         FastAPI + templates
├─ data/           leads.db, audits/, screenshots
├─ start.ps1       launch web UI
└─ run-daily.ps1   scheduled run
```

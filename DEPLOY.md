# Deploy guide — Lead Machine on any device, 24/7, $0

## What runs where (honest architecture)

| Part | Where | Why |
|---|---|---|
| Scraper + verifier + Lighthouse + Playwright + SQLite DB | **Oracle Always Free VM** (or this laptop) | Needs a real machine, browser, disk. Serverless (Vercel) cannot run Playwright/Lighthouse/SQLite — **do not deploy the engine to Vercel**. |
| Web UI | Same VM, port 8777 | One process serves UI + API + exports |
| GitHub | Code backup / deploy source | DB and `.env` are git-ignored (they stay on the machine) |

Result: create the free Oracle VM once → open `http://VM-IP:8777` from phone/laptop/any device, 24/7, laptop off.

---

## 1. Free API keys (5 minutes, needs YOUR Google account — code already supports them)

Code reads these from `lead-stack/.env` (copy `.env.example` → `.env`). Everything works without them; they only raise limits/quality.

**a) PageSpeed Insights API key (free, 25,000 calls/day)**
1. console.cloud.google.com → create project (any name) → APIs & Services → Library → enable **PageSpeed Insights API**
2. Credentials → Create credentials → API key → paste into `.env` as `PAGESPEED_API_KEY=...`
   (Keyless calls work but rate-limit to ~429; the key removes that.)
3. Note: enabling an API on a free project needs no billing for PageSpeed.

**b) Google Places API (New) key (free tier 10,000 calls/month, needs billing account on YOUR Google account)**
1. Same project → enable billing (Google requires a card; free tier covers normal use — set a budget alert at $1).
2. Library → **Places API (New)** → Enable → Credentials → API key → `GOOGLE_MAPS_API_KEY=...`
3. I cannot create this for you: it requires your Google sign-in + billing consent.

**c) Google Sheets export (optional, free)**
1. Project → IAM → Service Accounts → create → Keys → JSON → save file, set `GOOGLE_SERVICE_ACCOUNT_JSON=<path-or-json>`
2. Create the target Google Sheet, share it with the service-account email (Editor).
3. `LEAD_SHEET_ID=<id-from-sheet-url>`

Then restart the server: `.\.venv\Scripts\python.exe -m lead_stack.cli doctor` shows optional-env status.

---

## 2. Oracle Cloud Always Free VM (free forever)

1. cloud.oracle.com → sign up (free tier, card required by Oracle for identity check only).
2. Compute → Instances → Create: **VM.Standard.A1.Flex** (4 OCPU / 24 GB free) or A1.Micro (free), Ubuntu 22.04.
3. Add SSH public key; note public IP.
4. Networking: add ingress rule **TCP 8777** (security list + network security group).
5. SSH in, then:

```bash
git clone https://github.com/YOU/lead-machine.git ~/lead-machine   # after step 3 below
cd ~/lead-machine && chmod +x oracle-setup.sh && ./oracle-setup.sh
```

`oracle-setup.sh` installs Python/Node/Chromium, installs deps, creates `.env`, and installs a systemd service (auto-restart + start on boot).
6. Paste your `.env` keys (step 1) on the VM, open `http://<VM-IP>:8777` from any device.
7. Optional daily batch cron is printed by the script.

To bring existing laptop leads over: copy `lead-stack/data/leads.db` to the VM's `data/` folder (that file is the entire database).

## 3. GitHub repo (this folder is already git-initialised)

```powershell
cd lead-stack
git add -A && git commit -m "Lead Machine: verified home-services lead engine + UI"
# create an EMPTY repo on github.com first, then:
git remote add origin https://github.com/YOU/lead-machine.git
git push -u origin main
```

`.gitignore` already excludes `.env`, `data/` (leads DB), `.venv`, `node_modules`.

## 4. Vercel — honest note

Vercel is serverless: no persistent disk (SQLite), 10–60s function limits, and no Chromium for Lighthouse/Playwright at free tier. The scraper engine **cannot** run there. If you later want a public marketing/read-only page on Vercel, host a static export of the dashboard there and keep the engine on the Oracle VM. For "use from any device", the VM URL above is the correct free path.

---

## Daily use

- **Batch of exactly 25 verified:** UI → Run Search → *Get 25 Verified*, or
  `.\.venv\Scripts\python.exe -m lead_stack.cli batch "plumber in Austin, Texas"`
- **CSV / XLSX / per-lead PDF:** UI → Reports & Export
- **Re-verify stale (>30 days):** `... cli refresh --days 30`
- **Retention purge (>60 days):** `... cli purge --days 60` (in `run-daily.ps1`)

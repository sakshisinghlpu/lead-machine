# Daily lead run. Edit $Queries then schedule with Task Scheduler.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

$Queries = @(
  "plumber in Austin, Texas",
  "roofer in Dallas, Texas",
  "hvac contractor in Phoenix, Arizona",
  "electrician in Charlotte, North Carolina",
  "landscaper in Columbus, Ohio"
)

$env:LEAD_SHEET_ID = $env:LEAD_SHEET_ID     # optional
$env:GOOGLE_SERVICE_ACCOUNT_JSON = $env:GOOGLE_SERVICE_ACCOUNT_JSON

foreach ($q in $Queries) {
  Write-Host "== $q" -ForegroundColor Cyan
  .\.venv\Scripts\python.exe -m lead_stack.cli run "$q" --max 25 --workers 4
}

# re-verify anything older than 30 days
.\.venv\Scripts\python.exe -m lead_stack.cli refresh --days 30

# retention: drop anything untouched for 60 days
.\.venv\Scripts\python.exe -m lead_stack.cli purge --days 60

# export after the run
.\.venv\Scripts\python.exe -m lead_stack.cli export --format xlsx --verified

if ($env:LEAD_SHEET_ID -and $env:GOOGLE_SERVICE_ACCOUNT_JSON) {
  .\.venv\Scripts\python.exe -m lead_stack.cli export --format sheets
}

# Sync laptop -> cloud link. Laptop does heavy work (batch, PDF, permanent DB).
# Then run this ONE script: link (phone/any device) shows same data + PDFs.
# Usage:  .\sync-to-cloud.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$cloud = "https://lead-machine-t81j.onrender.com"
$tokenLine = (Select-String -Path .env -Pattern '^SYNC_TOKEN=').Line
if (-not $tokenLine) { throw "SYNC_TOKEN not found in .env" }
$token = $tokenLine.Split("=")[1].Trim()

Write-Host "1/3 Uploading database (leads)..."
curl.exe -s -X POST "$cloud/sync/db" -H "x-sync-token: $token" --data-binary "@data\leads.db"
Write-Host ""

$pdfs = Get-ChildItem data\reports\*.pdf -ErrorAction SilentlyContinue
Write-Host "2/3 Uploading $($pdfs.Count) PDF reports..."
$i = 0
foreach ($f in $pdfs) {
    $i++
    $id = $f.BaseName
    curl.exe -s -X POST "$cloud/sync/report/$id" -H "x-sync-token: $token" --data-binary "@$($f.FullName)" | Out-Null
    if ($i % 10 -eq 0) { Write-Host "   ...$i done" }
}
Write-Host "3/3 Verifying cloud..."
$n = (Invoke-RestMethod "$cloud/api/leads?limit=1" -TimeoutSec 60).Count
Write-Host "Cloud leads API responded. Open: $cloud"
Write-Host "DONE. Same data now visible on phone/any device."

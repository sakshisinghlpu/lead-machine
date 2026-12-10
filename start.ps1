# Start Lead Machine web UI
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
Write-Host "Lead Machine  ->  http://127.0.0.1:8777" -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8777"
.\.venv\Scripts\python.exe -m lead_stack.cli serve --host 0.0.0.0 --port 8777

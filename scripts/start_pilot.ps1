# Start everything MintFlow needs during the pilot, each in its own window.
#   Dashboard (this PC only):  http://127.0.0.1:8000
#   Public pages (short links, staff redeem page):  port 8001, exposed via Cloudflare Tunnel
#   Worker: Telegram approvals, reminders, Instagram publishing, insights
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\start_pilot.ps1 [-Tunnel]
param([switch]$Tunnel)
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
Set-Location $root
& $py -m mintflow.cli backup | Write-Host
Start-Process powershell -WorkingDirectory $root -ArgumentList "-NoExit", "-Command",
  "& '$py' -m uvicorn mintflow.api:app --host 127.0.0.1 --port 8000"
Start-Process powershell -WorkingDirectory $root -ArgumentList "-NoExit", "-Command",
  "& '$py' -m uvicorn mintflow.public:app --host 127.0.0.1 --port 8001"
Start-Process powershell -WorkingDirectory $root -ArgumentList "-NoExit", "-Command",
  "& '$py' -m mintflow.cli worker"
if ($Tunnel) {
  if (Get-Command cloudflared -ErrorAction SilentlyContinue) {
    Start-Process powershell -ArgumentList "-NoExit", "-Command",
      "cloudflared tunnel --url http://127.0.0.1:8001"
    Write-Host "Copy the https://...trycloudflare.com address into MINTFLOW_PUBLIC_BASE_URL in .env"
  } else {
    Write-Host "cloudflared not installed: winget install Cloudflare.cloudflared"
  }
}
Write-Host "Started. Dashboard: http://127.0.0.1:8000  Pilot numbers: http://127.0.0.1:8000/pilot"

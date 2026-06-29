# Clear buyer chat history and restart demo dashboards (PowerShell).
#   .\scripts\reset_buyer_chat.ps1

$ErrorActionPreference = "Continue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Tmp = Join-Path $Root ".tmp"

Write-Host "=== Reset buyer chat + restart dashboards ===" -ForegroundColor Cyan

function Stop-PortListener {
    param([int]$Port)
    try {
        Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    } catch {}
}

Write-Host "Stopping dashboard listeners (8090,8095,8096,8097)..." -ForegroundColor Yellow
foreach ($port in @(8090, 8095, 8096, 8097)) {
    Stop-PortListener -Port $port
}
Start-Sleep -Seconds 2

foreach ($name in @("buyer_chat.db", "buyer_chat.db-wal", "buyer_chat.db-shm")) {
    $p = Join-Path $Tmp $name
    if (Test-Path $p) {
        try {
            Remove-Item $p -Force -ErrorAction Stop
            Write-Host "  removed $name" -ForegroundColor DarkGray
        } catch {
            Write-Warning "Could not remove $name (buyer still running?)"
        }
    }
}

Set-Location $Root
& (Join-Path $Root "scripts\start_demo.ps1")

Start-Sleep -Seconds 3
try {
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:8095/api/sessions/clear" -Method POST -TimeoutSec 10
    if ($r.cleared) {
        Write-Host "  buyer sessions cleared via API" -ForegroundColor Green
    }
} catch {
    Write-Host "  skip API clear; restart buyer once for /api/sessions/clear" -ForegroundColor DarkGray
}

Write-Host ""
Write-Host "Hard-refresh buyer port 8095 and merchant port 8096 in the browser." -ForegroundColor Cyan
Write-Host ""
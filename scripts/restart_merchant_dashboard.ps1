# Restart host merchant dashboard only (port 8096). ACP sync does NOT reload this UI.
# Usage: .\scripts\restart_merchant_dashboard.ps1

$ErrorActionPreference = "Continue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Port = 8096

function Stop-PortListener {
    param([int]$P)
    try {
        Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue |
            ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    } catch {}
}

Write-Host "Stopping old merchant dashboard listeners on $Port..." -ForegroundColor Yellow
Stop-PortListener -Port $Port
Start-Sleep -Seconds 2
Stop-PortListener -Port $Port

$script = Join-Path $Root "src\hermes-skills\merchant\scripts\combined_merchant_dashboard.py"
if (-not (Test-Path $script)) { Write-Error "Missing $script" }

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = "python"
$psi.Arguments = "`"$script`""
$psi.WorkingDirectory = $Root
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true
[void][System.Diagnostics.Process]::Start($psi)
Start-Sleep -Seconds 2

try {
    $html = (Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -TimeoutSec 8).Content
    if ($html -match 'data-nav="shipping"') {
        Write-Host "Merchant UI OK (Shipping nav present): http://127.0.0.1:$Port" -ForegroundColor Green
    } elseif ($html -match 'role-pill-wrap') {
        Write-Warning "Still serving OLD UI (role pill). Kill failed or wrong file?"
    } else {
        Write-Host "Merchant UI responding: http://127.0.0.1:$Port" -ForegroundColor Green
    }
} catch {
    Write-Warning "http://127.0.0.1:$Port not up yet: $_"
}

Write-Host "Hard-refresh the browser tab (Ctrl+Shift+R) on http://127.0.0.1:$Port" -ForegroundColor Cyan
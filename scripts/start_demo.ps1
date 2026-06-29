# One-command demo stack (Windows PowerShell, ASCII only).
#   Set-Location F:\HermesVision\NousHackathon
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
#   .\scripts\start_demo.ps1

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

function Start-DemoProcess {
    param(
        [string]$RelPath,
        [hashtable]$ExtraEnv = @{}
    )
    $script = Join-Path $Root $RelPath
    if (-not (Test-Path $script)) {
        Write-Error "Missing script: $script"
    }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "python"
    $psi.Arguments = "`"$script`""
    $psi.WorkingDirectory = $Root
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    foreach ($k in $ExtraEnv.Keys) {
        $psi.Environment[$k] = [string]$ExtraEnv[$k]
    }
    [void][System.Diagnostics.Process]::Start($psi)
    Start-Sleep -Milliseconds 800
}

function Wait-HttpOk {
    param(
        [string]$Url,
        [int]$Seconds = 45
    )
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $null = Invoke-RestMethod -Uri $Url -TimeoutSec 4
            return $true
        } catch {
            Start-Sleep -Seconds 1
        }
    }
    return $false
}

function Stop-PortListener {
    param([int]$Port)
    try {
        Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    } catch {}
}

Write-Host "=== Nous Market demo stack ===" -ForegroundColor Cyan
& (Join-Path $Root "scripts\sync_merchant_acp.ps1")
if ($LASTEXITCODE -ne 0) {
    Write-Host "  (ACP sync skipped or failed; local dashboards will still start.)" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Freeing dashboard ports (avoid stale UI on 8096)..." -ForegroundColor DarkGray
foreach ($port in @(8095, 8096, 8097)) { Stop-PortListener -Port $port }
Start-Sleep -Seconds 2

Write-Host "Starting dashboards (hidden, no extra console windows)..." -ForegroundColor Green

Start-DemoProcess -RelPath "src\registry\main.py" -ExtraEnv @{ MERCHANT_HOST = "127.0.0.1" }
Start-DemoProcess -RelPath "src\hermes-skills\shopper\scripts\buyer_dashboard.py" -ExtraEnv @{ REGISTRY_HOST = "127.0.0.1" }
Start-DemoProcess -RelPath "src\hermes-skills\merchant\scripts\combined_merchant_dashboard.py"
Start-DemoProcess -RelPath "src\hermes-skills\merchant\scripts\exchange_theater.py"

Write-Host "Waiting for services..." -ForegroundColor Yellow
$acpOk = Wait-HttpOk -Url "http://127.0.0.1:8081/health" -Seconds 60
$buyerOk = Wait-HttpOk -Url "http://127.0.0.1:8095/" -Seconds 30
$theaterOk = Wait-HttpOk -Url "http://127.0.0.1:8097/" -Seconds 30
$merchantOk = Wait-HttpOk -Url "http://127.0.0.1:8096/" -Seconds 30

Write-Host ""
if ($acpOk) { Write-Host "  acp_ok     http://127.0.0.1:8081/health" -ForegroundColor Green } else { Write-Host "  acp_FAIL   (is merchant Docker sandbox running?)" -ForegroundColor Red }
if ($buyerOk) { Write-Host "  buyer_ok   http://127.0.0.1:8095" -ForegroundColor Green } else { Write-Host "  buyer_FAIL" -ForegroundColor Red }
if ($theaterOk) { Write-Host "  exchange_ok http://127.0.0.1:8097" -ForegroundColor Green } else { Write-Host "  theater_FAIL" -ForegroundColor Red }
if ($merchantOk) { Write-Host "  merchant_ok http://127.0.0.1:8096" -ForegroundColor Green } else { Write-Host "  merchant_FAIL" -ForegroundColor Red }

Write-Host ""
Write-Host "Open these three tabs for recording:" -ForegroundColor Cyan
Write-Host "  Buyer    http://127.0.0.1:8095"
Write-Host "  Theater  http://127.0.0.1:8097"
Write-Host "  Merchant http://127.0.0.1:8096"
Write-Host ""
Write-Host "Optional check:" -ForegroundColor DarkGray
Write-Host "  python .\scripts\webbridge_dry_run.py"
Write-Host ""
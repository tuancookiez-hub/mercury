# One-shot: wait for Docker engine, start merchant container if stopped, sync ACP, start dashboards.
#   Set-Location F:\HermesVision\NousHackathon
#   .\scripts\bring_up_demo.ps1

$ErrorActionPreference = "Continue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

$DockerExe = "C:\Program Files\Docker\Docker\resources\bin\docker.exe"
if (-not (Test-Path $DockerExe)) {
    $DockerExe = "docker"
}

function Test-DockerEngine {
    & $DockerExe info 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function Wait-DockerEngine {
    param([int]$Seconds = 120)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-DockerEngine) { return $true }
        Start-Sleep -Seconds 3
    }
    return $false
}

Write-Host "=== Bring up Nous Market demo ===" -ForegroundColor Cyan

if (-not (Test-DockerEngine)) {
    Write-Host "Docker engine is off. Starting Docker Desktop..." -ForegroundColor Yellow
    $dd = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (Test-Path $dd) {
        Start-Process $dd
    }
    Write-Host "Waiting up to 45s for Docker engine..." -ForegroundColor Yellow
    if (-not (Wait-DockerEngine -Seconds 45)) {
        Write-Host ""
        Write-Host "Docker engine still not ready." -ForegroundColor Red
        Write-Host "  1. Open Docker Desktop from the taskbar" -ForegroundColor White
        Write-Host "  2. Wait until it says Engine running (green)" -ForegroundColor White
        Write-Host "  3. In NemoClaw, start the MERCHANT sandbox" -ForegroundColor White
        Write-Host "  4. Run this script again: .\scripts\bring_up_demo.ps1" -ForegroundColor White
        Write-Host ""
        Write-Host "Starting local UIs only (buyer/merchant/theater)..." -ForegroundColor Yellow
        & (Join-Path $Root "scripts\start_demo.ps1")
        exit 1
    }
    Write-Host "  Docker engine is up." -ForegroundColor Green
}

$merchantName = & $DockerExe ps -a --format "{{.Names}}" 2>$null | Where-Object { $_ -match "openshell-nous-hackathon-merchant" } | Select-Object -First 1
if ($merchantName) {
    $running = & $DockerExe ps --format "{{.Names}}" 2>$null | Where-Object { $_ -eq $merchantName }
    if (-not $running) {
        Write-Host "Starting stopped container: $merchantName" -ForegroundColor Yellow
        & $DockerExe start $merchantName
        Start-Sleep -Seconds 8
    } else {
        Write-Host "Merchant container running: $merchantName" -ForegroundColor Green
    }
} else {
    Write-Host ""
    Write-Host "No merchant sandbox container found on this machine." -ForegroundColor Red
    Write-Host "Open NemoClaw -> start the MERCHANT sandbox for Nous Hackathon, then run:" -ForegroundColor Yellow
    Write-Host "  .\scripts\bring_up_demo.ps1" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "Starting local UIs only..." -ForegroundColor Yellow
    & (Join-Path $Root "scripts\start_demo.ps1")
    exit 2
}

& (Join-Path $Root "scripts\sync_merchant_acp.ps1")
& (Join-Path $Root "scripts\start_demo.ps1")

Write-Host ""
Write-Host "Open in browser (Ctrl+F5):" -ForegroundColor Cyan
Write-Host "  Buyer    http://127.0.0.1:8095"
Write-Host "  Merchant http://127.0.0.1:8096"
Write-Host "  Theater  http://127.0.0.1:8097"
Write-Host ""
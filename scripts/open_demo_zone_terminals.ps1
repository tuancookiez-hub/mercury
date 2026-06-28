# Open labeled Windows Terminal tabs for Mercury demo "two Docker zones" recording.
# Run from repo root: .\scripts\open_demo_zone_terminals.ps1

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Get-DockerExe {
    if (Get-Command docker -ErrorAction SilentlyContinue) { return "docker" }
    return "wsl.exe"
}

$docker = Get-DockerExe
$hermes = & $docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -match "openshell-nous-hackathon-hermes" } | Select-Object -First 1
$merchant = & $docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -match "openshell-nous-hackathon-merchant" } | Select-Object -First 1

if (-not $hermes) { $hermes = "openshell-nous-hackathon-hermes" }
if (-not $merchant) { $merchant = "openshell-nous-hackathon-merchant" }

$wt = "wt.exe"
if (-not (Get-Command $wt -ErrorAction SilentlyContinue)) {
    Write-Host "Windows Terminal (wt.exe) not found. Run these manually:" -ForegroundColor Yellow
    Write-Host "  docker exec -it $hermes bash"
    Write-Host "  docker exec -it $merchant bash"
    exit 1
}

# Tab 1: buyer agent sandbox | Tab 2: merchant ACP sandbox | Tab 3: host dashboards
$cmd1 = "docker exec -it $hermes bash -lc `"echo '=== BUYER AGENT SANDBOX (NemoHermes) ==='; hostname; pwd; echo 'Bridge: buyer_agent_bridge.py'; echo 'Dashboard UI is on Windows host :8095'; bash`""
$cmd2 = "docker exec -it $merchant bash -lc `"echo '=== MERCHANT ACP SANDBOX (Nous Market) ==='; hostname; curl -sf http://127.0.0.1:8081/health | head -c 200; echo; echo 'Merchant console UI is on Windows host :8096'; bash`""
$cmd3 = "cd `"$root`"; Write-Host '=== HOST — Mercury dashboards ===' -ForegroundColor Cyan; Write-Host 'Buyer  http://127.0.0.1:8095'; Write-Host 'Merchant http://127.0.0.1:8096'; Write-Host 'Theater  http://127.0.0.1:8097'; powershell -NoExit"

& $wt -w 0 new-tab --title "Buyer sandbox" powershell -NoExit -Command $cmd1 `
    `; new-tab --title "Merchant sandbox" powershell -NoExit -Command $cmd2 `
    `; new-tab --title "Host dashboards" powershell -NoExit -Command $cmd3

Write-Host "Opened 3 WT tabs: Buyer sandbox | Merchant sandbox | Host" -ForegroundColor Green
# Restart buyer dashboard only (:8095). Run from PowerShell interactively, NOT from Hermes/git-bash via powershell.exe.
# Agents: use scripts/restart_buyer_dashboard.sh instead (powershell.exe from MSYS often hangs until /reset).
#   Set-Location F:\HermesVision\NousHackathon
#   .\scripts\restart_buyer_dashboard.ps1

$ErrorActionPreference = "Continue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BuyerScript = Join-Path $Root "src\hermes-skills\shopper\scripts\buyer_dashboard.py"

function Stop-PortListener {
    param([int]$Port)
    try {
        Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    } catch {}
}

Write-Host "Stopping :8095 listeners..." -ForegroundColor Yellow
Stop-PortListener -Port 8095
Start-Sleep -Seconds 2

if (-not (Test-Path $BuyerScript)) {
    Write-Error "Missing $BuyerScript"
    exit 1
}

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = "python"
$psi.Arguments = "`"$BuyerScript`""
$psi.WorkingDirectory = $Root
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true
[void][System.Diagnostics.Process]::Start($psi)

$deadline = (Get-Date).AddSeconds(30)
$ok = $false
while ((Get-Date) -lt $deadline) {
    try {
        $null = Invoke-WebRequest -Uri "http://127.0.0.1:8095/" -UseBasicParsing -TimeoutSec 4
        $ok = $true
        break
    } catch {
        Start-Sleep -Seconds 1
    }
}

if ($ok) {
    Write-Host "Buyer dashboard OK http://127.0.0.1:8095" -ForegroundColor Green
    exit 0
}

Write-Host "Buyer dashboard did not respond on :8095 within 30s" -ForegroundColor Red
exit 1
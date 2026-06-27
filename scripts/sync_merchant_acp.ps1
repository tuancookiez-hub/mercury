# Sync merchant ACP + restart inside NemoClaw merchant sandbox (Windows PowerShell).
# Usage (from repo root):
#   .\scripts\sync_merchant_acp.ps1
#   .\scripts\sync_merchant_acp.ps1 -ContainerName "openshell-nous-hackathon-merchant-...."

param(
    [string]$ContainerName = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)

function Test-DockerReady {
    try {
        $null = docker version 2>&1
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

if (-not (Test-DockerReady)) {
    Write-Warning "Docker is not running. Skip ACP sync. Start Docker Desktop + NemoClaw merchant sandbox, then run this script again."
    exit 0
}

if (-not $ContainerName) {
    $names = docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -match "openshell-nous-hackathon-merchant" }
    if (-not $names) {
        Write-Warning "No running openshell-nous-hackathon-merchant container. Start the merchant sandbox in NemoClaw, then run: .\scripts\sync_merchant_acp.ps1"
        exit 0
    }
    $ContainerName = @($names)[0]
}

Write-Host "Using container: $ContainerName"

$acpSrc = Join-Path $Root "src\hermes-skills\merchant\scripts\acp_server.py"
$shSrc  = Join-Path $Root "scripts\restart_merchant_acp_in_sandbox.sh"

docker cp $acpSrc "${ContainerName}:/sandbox/project/src/hermes-skills/merchant/scripts/acp_server.py"
docker cp $shSrc  "${ContainerName}:/sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh"

$bridgeSrc = Join-Path $Root "src\hermes-skills\merchant\scripts\merchant_agent_bridge.py"
$buyerNames = docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -match "openshell-nous-hackathon-hermes" }
if ($buyerNames) {
    $BuyerContainer = @($buyerNames)[0]
    Write-Host "Syncing merchant agent bridge to buyer sandbox: $BuyerContainer"
    docker cp $bridgeSrc "${BuyerContainer}:/sandbox/project/src/hermes-skills/merchant/scripts/merchant_agent_bridge.py"
}

Write-Host "Restarting ACP in container (~10s)..."
$bashCmd = "sed -i 's/\r$//' /sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh 2>/dev/null || true; bash /sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh"
docker exec $ContainerName bash -c $bashCmd
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Restart script returned exit code $LASTEXITCODE - check: docker exec $ContainerName tail -30 /tmp/bob.log"
}

Write-Host ""
Write-Host "Done. Next command:"
Write-Host "  .\scripts\start_demo.ps1"
Write-Host ""
Write-Host "Browser:"
Write-Host ('  Buyer    http://127.0.0.1:8095')
Write-Host ('  Theater  http://127.0.0.1:8097')
Write-Host ('  Merchant http://127.0.0.1:8096')
Write-Host ""
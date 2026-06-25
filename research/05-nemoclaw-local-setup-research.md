# NemoClaw Local Setup Research — Windows + WSL2 + Hermes

Date: 2026-06-17
Workspace: `F:\HermesVision\NousHackathon`

## Purpose

The first implementation milestone for the hackathon is to get **Hermes running inside NemoClaw/OpenShell** on this Windows machine before building the Stripe demo.

The project scoring thesis depends on making NemoClaw visible in the actual runtime path:

```text
User task → Hermes agent → NemoClaw/OpenShell sandbox → Stripe operation
```

If Hermes runs outside NemoClaw, the demo weakens into a normal Stripe agent app.

## Current machine state observed

Ran from the project workspace:

```bash
pwd
wsl.exe -l -v
docker --version
node --version
npm --version
```

Observed:

```text
/f/HermesVision/NousHackathon

WSL distributions:
* Ubuntu    Stopped    2

Docker CLI:
command not found

Node:
v24.14.0

npm:
11.9.0
```

Interpretation:

- WSL2 is already installed and has an Ubuntu distro.
- Ubuntu is currently stopped, but usable.
- Node/npm on the Windows/Git-Bash side already satisfy NemoClaw's minimum versions.
- Docker is not available in this shell.
- NemoClaw on Windows requires running inside WSL2 with Docker Desktop's WSL backend/integration, not normal Windows Git-Bash.

## Primary-source requirements

Source: NVIDIA NemoClaw docs from the public GitHub repository and rendered docs.

### Hardware

Minimum:

| Resource | Minimum |
|---|---:|
| CPU | 4 vCPU |
| RAM | 8 GB |
| Disk | 20 GB free |

Recommended:

| Resource | Recommended |
|---|---:|
| CPU | 4+ vCPU |
| RAM | 16 GB |
| Disk | 40 GB free |

NVIDIA notes that the sandbox image is about **2.4 GB compressed**, and Docker/k3s/OpenShell can use enough memory during image push/build to OOM a low-memory machine.

### Software

Required:

| Dependency | Required version/path |
|---|---|
| Node.js | 22.16+ |
| npm | 10+ |
| Docker | Docker Engine / Docker Desktop / Colima on supported platform |
| Windows path | WSL2 + Docker Desktop WSL backend |

For Windows specifically:

- Windows 10 build 19041+ or Windows 11.
- WSL2.
- Ubuntu in WSL.
- Docker Desktop using WSL2 backend.
- Docker Desktop WSL integration enabled for the Ubuntu distro.
- All NemoClaw commands run **inside WSL**, not PowerShell/Git-Bash.

## Official Windows preparation path

NVIDIA provides a Windows bootstrap script:

```powershell
Invoke-WebRequest -Uri 'https://raw.githubusercontent.com/NVIDIA/NemoClaw/main/scripts/bootstrap-windows.ps1' -OutFile "$env:TEMP\bootstrap-windows.ps1"; powershell.exe -ExecutionPolicy Bypass -File "$env:TEMP\bootstrap-windows.ps1"
```

The script:

- requests Administrator privileges when needed,
- enables WSL2 Windows features,
- installs or opens Ubuntu 24.04,
- installs and starts Docker Desktop,
- enables Docker Desktop WSL integration for the target distro,
- verifies Docker from WSL,
- prints the NemoClaw installer command to run inside Ubuntu.

Important: the bootstrap script prepares Windows/WSL/Docker only. It does **not** install NemoClaw itself.

## Official Hermes quickstart path

Use NemoHermes when NemoClaw should create an OpenShell sandbox that runs Hermes instead of OpenClaw.

Official install command inside WSL/Linux shell:

```bash
export NEMOCLAW_AGENT=hermes
curl -fsSL https://www.nvidia.com/nemoclaw.sh | bash
```

If NemoClaw is already installed:

```bash
nemohermes onboard
```

`nemohermes` is an alias for `nemoclaw` with Hermes pre-selected.

The onboard wizard asks for:

1. inference provider,
2. model,
3. required credential,
4. sandbox name,
5. messaging channels,
6. network policy tier/presets.

Default Hermes sandbox name is `hermes`, but for this hackathon use a distinct sandbox name such as:

```text
nous-hackathon-hermes
```

Valid sandbox names must be lowercase, 1–63 chars, start with a letter, contain only letters/numbers/internal hyphens, and end with a letter or number.

## What NemoClaw creates for Hermes

On successful onboarding, NemoClaw:

- writes Hermes config into `/sandbox/.hermes`,
- routes model traffic through `inference.local`,
- starts the Hermes gateway inside the sandbox,
- applies Hermes baseline network policy,
- forwards the Hermes dashboard on port `18789`,
- forwards OpenAI-compatible API on port `8642`,
- provides a terminal connect command.

Expected ready summary shape:

```text
NemoHermes is ready

Sandbox:  nous-hackathon-hermes
Model:    <chosen model/provider>

Access
  Hermes Agent Dashboard
  http://127.0.0.1:18789/

  Hermes Agent OpenAI-compatible API
  http://127.0.0.1:8642/v1

Terminal:
  nemohermes nous-hackathon-hermes connect

Manage later
  Status:      nemohermes nous-hackathon-hermes status
  Logs:        nemohermes nous-hackathon-hermes logs --follow
  Model:       nemohermes inference set --model <model> --provider <provider> --sandbox nous-hackathon-hermes
  Policies:    nemohermes nous-hackathon-hermes policy-add
```

## Recommended first-run strategy

Do **interactive onboarding** first, not non-interactive.

Reason: this is alpha tooling + Windows WSL2 + Docker Desktop. Interactive onboarding gives better prompts and recovery messages. Once the flow works, we can script it for the demo.

Recommended first sandbox:

```bash
export NEMOCLAW_AGENT=hermes
export NEMOCLAW_TRACE=1
curl -fsSL https://www.nvidia.com/nemoclaw.sh | bash
```

Choose:

```text
Sandbox name: nous-hackathon-hermes
```

Keep `NEMOCLAW_TRACE=1` because onboarding traces redact secrets and help us debug first-run failures.

## Provider choice

NemoClaw's Hermes wizard supports choosing an inference provider/model. The quickest hackathon route is whatever credential we can supply immediately.

Options:

1. **Nous Portal OAuth** — best if available, because Hermes managed tool gateways can be selected during onboarding and mapped to policy presets.
2. **NVIDIA Endpoints** — very aligned with sponsor stack; non-interactive env var example uses `NVIDIA_INFERENCE_API_KEY`.
3. **Existing OpenRouter/OpenAI-compatible provider** — practical fallback if NemoClaw supports it in the wizard.
4. **Local Ollama** — avoids cloud keys but adds model download/runtime complexity; not ideal for first demo unless already installed and fast.

For first successful boot, optimize for lowest setup friction. We can switch provider later with:

```bash
nemohermes inference set --model <model> --provider <provider> --sandbox nous-hackathon-hermes
```

## Important Windows caveat

Do not run NemoClaw from this Git-Bash terminal directly.

Correct flow:

```text
Windows host
  ↓
WSL2 Ubuntu terminal
  ↓
Docker Desktop WSL backend reachable from Ubuntu
  ↓
NemoClaw installer/onboard
  ↓
NemoHermes sandbox
```

## Known failure points to watch

### Docker unavailable from WSL

Check inside WSL:

```bash
docker info
```

If it fails:

- start Docker Desktop,
- enable Settings → Resources → WSL integration → Ubuntu,
- rerun `docker info` inside WSL.

### Node too old inside WSL

The Windows shell has Node 24, but WSL may not. Check inside WSL:

```bash
node --version
npm --version
```

NemoClaw requires Node 22.16+ and npm 10+.

The installer may install Node via nvm if needed.

### `nemoclaw` not found after install

Run:

```bash
source ~/.bashrc
```

or open a new WSL terminal.

If using source checkout install, ensure `~/.local/bin` is on PATH.

### Docker permission denied

On Linux/WSL, if Docker is reachable but permission denied:

```bash
sudo usermod -aG docker $USER
newgrp docker
```

Then rerun onboarding.

### Port conflicts

Hermes dashboard uses `18789`; API uses `8642`.

If `18789` is occupied, NemoClaw scans `18789`–`18799`, or use:

```bash
nemohermes onboard --control-ui-port <port>
```

Do not use `8642` as dashboard port.

### Slow first build

The first Hermes build can take several minutes because NemoClaw builds the Hermes sandbox base image if not cached.

For slow first run, increase timeout before onboarding:

```bash
export NEMOCLAW_SANDBOX_READY_TIMEOUT=600
```

## Verification checklist

A NemoClaw/Hermes install is not considered ready until these work from WSL:

```bash
nemohermes list
nemohermes nous-hackathon-hermes status
nemohermes nous-hackathon-hermes logs --tail 100
nemohermes nous-hackathon-hermes connect
```

And from Windows/browser:

```text
http://127.0.0.1:18789/
http://127.0.0.1:8642/v1
```

For the hackathon, the real verification is:

1. Hermes prompt runs inside the sandbox.
2. NemoClaw/OpenShell status shows the sandbox live.
3. Network policy can be inspected/modified.
4. A forbidden egress or forbidden Stripe action can be demonstrated as blocked.

## Recommended next action

Before installing NemoClaw, run a WSL readiness check:

```bash
wsl.exe -d Ubuntu -- bash -lc 'set -e; echo WSL=$(uname -a); echo USER=$(whoami); echo HOME=$HOME; command -v docker || true; docker info >/tmp/docker-info.txt 2>&1 && echo docker=ok || { echo docker=fail; tail -40 /tmp/docker-info.txt; }; command -v node || true; node --version 2>/dev/null || true; command -v npm || true; npm --version 2>/dev/null || true; df -h ~; free -h'
```

If Docker fails, fix Docker Desktop WSL integration before attempting NemoClaw.

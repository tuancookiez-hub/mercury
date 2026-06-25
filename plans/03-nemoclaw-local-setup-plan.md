# Plan — Get Hermes Running Inside NemoClaw

Date: 2026-06-17
Workspace: `F:\HermesVision\NousHackathon`
Status: planning only; no install executed yet

## Goal

Before building the Stripe hackathon demo, get a working **NemoHermes** sandbox:

```text
Hermes Agent running inside NemoClaw/OpenShell on WSL2 Ubuntu
```

This is the foundation for the later Stripe demo.

## Current status

Confirmed from this workspace:

- WSL2 exists.
- Ubuntu distro exists and is WSL version 2.
- WSL Ubuntu boots successfully.
- WSL user is `tuanc`; home is `/home/tuanc`.
- Root WSL filesystem has ~954 GB free.
- Project drive `/mnt/f` has ~152 GB free.
- WSL memory available is ~14 GiB, swap is 4 GiB.
- Docker is **not installed/reachable inside WSL**: `docker: command not found`.
- `npm` is visible via Windows path (`/mnt/c/Program Files/nodejs/npm`) but `node` was not found in WSL readiness output, so WSL-native Node.js needs verification/installation before NemoClaw onboarding.

Current blocker: prepare WSL with Docker Desktop WSL integration and WSL-native Node/npm before running the NemoClaw installer.

## Phase 0 — Keep artifacts in this workspace

All hackathon files stay under:

```text
F:\HermesVision\NousHackathon
```

For WSL commands, this path appears as:

```bash
/mnt/f/HermesVision/NousHackathon
```

or sometimes via Git-Bash/MSYS as:

```bash
/f/HermesVision/NousHackathon
```

When running NemoClaw from WSL, use `/mnt/f/HermesVision/NousHackathon` for project files.

## Phase 1 — WSL readiness check

Run from this Hermes session or Git-Bash:

```bash
wsl.exe -d Ubuntu -- bash -lc 'set -e; echo "== OS =="; uname -a; echo "== user =="; whoami; echo "HOME=$HOME"; echo "== docker =="; command -v docker || true; docker info >/tmp/docker-info.txt 2>&1 && echo docker=ok || { echo docker=fail; tail -80 /tmp/docker-info.txt; }; echo "== node =="; command -v node || true; node --version 2>/dev/null || true; echo "== npm =="; command -v npm || true; npm --version 2>/dev/null || true; echo "== disk =="; df -h ~ /mnt/f 2>/dev/null || df -h ~; echo "== memory =="; free -h'
```

Expected minimum:

```text
docker=ok
node >= 22.16
npm >= 10
>= 20 GB free disk, preferably 40 GB
>= 8 GB RAM, preferably 16 GB
```

## Phase 2 — Fix WSL prerequisites

The readiness check showed:

```text
docker=fail
bash: line 1: docker: command not found
node: not found in output
npm: /mnt/c/Program Files/nodejs/npm, version 11.9.0
```

So before NemoClaw, fix two things inside/for WSL:

### 2A — Docker Desktop WSL integration

Do this manually on Windows:

1. Install/open **Docker Desktop**.
2. Settings → General → enable WSL2 backend if not already enabled.
3. Settings → Resources → WSL integration.
4. Enable integration for `Ubuntu`.
5. Apply/restart Docker Desktop.
6. Re-run:

```bash
wsl.exe -d Ubuntu -- bash -lc 'docker info'
```

### 2B — WSL-native Node.js

NemoClaw requires Node.js 22.16+ and npm 10+ inside the Linux environment where onboarding runs.

Check again after Docker setup:

```bash
wsl.exe -d Ubuntu -- bash -lc 'command -v node; node --version; command -v npm; npm --version'
```

If `node` is still missing or too old, install Node 22+ inside WSL. Preferred path is `nvm`:

```bash
wsl.exe -d Ubuntu -- bash -lc 'curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash'
wsl.exe -d Ubuntu -- bash -lc 'source ~/.bashrc && nvm install 22 && nvm use 22 && node --version && npm --version'
```

Alternative: let the NemoClaw installer repair Node if it offers to, but pre-installing Node reduces first-run ambiguity.

If Docker Desktop is missing, NVIDIA's official bootstrap script can prepare WSL/Docker from PowerShell:

```powershell
Invoke-WebRequest -Uri 'https://raw.githubusercontent.com/NVIDIA/NemoClaw/main/scripts/bootstrap-windows.ps1' -OutFile "$env:TEMP\bootstrap-windows.ps1"; powershell.exe -ExecutionPolicy Bypass -File "$env:TEMP\bootstrap-windows.ps1"
```

Note: run that from Windows PowerShell, not inside WSL.

## Phase 3 — Install/onboard NemoHermes interactively

Open WSL Ubuntu and run:

```bash
cd /mnt/f/HermesVision/NousHackathon
export NEMOCLAW_AGENT=hermes
export NEMOCLAW_TRACE=1
export NEMOCLAW_SANDBOX_READY_TIMEOUT=600
curl -fsSL https://www.nvidia.com/nemoclaw.sh | bash
```

When prompted:

```text
Sandbox name: nous-hackathon-hermes
```

Use interactive mode for the first run. Do not script credentials into files.

## Phase 4 — Choose inference provider

Recommended order:

1. Nous Portal OAuth if available — best Hermes-managed-tools path.
2. NVIDIA Endpoints — sponsor-aligned; likely asks for `NVIDIA_INFERENCE_API_KEY`.
3. Existing OpenRouter/OpenAI-compatible provider — fallback if wizard supports it cleanly.
4. Local Ollama — fallback only if we want no cloud key and can tolerate model setup time.

Do not store provider keys in this repo.

## Phase 5 — Verify NemoHermes is live

After onboarding, run inside WSL:

```bash
nemohermes list
nemohermes nous-hackathon-hermes status
nemohermes nous-hackathon-hermes logs --tail 100
```

Then connect:

```bash
nemohermes nous-hackathon-hermes connect
```

Inside the sandbox, run Hermes CLI if needed:

```bash
hermes
```

Open in browser:

```text
http://127.0.0.1:18789/
```

Check API URL:

```text
http://127.0.0.1:8642/v1
```

## Phase 6 — Minimal hackathon proof

Before adding Stripe, produce a proof artifact in `docs/`:

```text
docs/nemoclaw-first-run.md
```

It should include:

- sandbox name,
- status command output,
- dashboard URL,
- API URL,
- one Hermes prompt/response from inside sandbox,
- policy/log snippet showing OpenShell/NemoClaw involvement,
- any failure/recovery notes.

## Phase 7 — Then integrate Stripe

Only after Phase 5 works, continue to Stripe:

1. Install/configure Stripe MCP or Stripe CLI inside the NemoHermes environment.
2. Add NemoClaw network policy/preset for required Stripe endpoints.
3. Run one allowed Stripe test-mode action.
4. Demonstrate one blocked unsafe action.
5. Save proof under `docs/stripe-inside-nemoclaw-proof.md`.

## Stop conditions

Stop and debug before proceeding if any of these fail:

- Docker unavailable inside WSL.
- Node/npm too old and installer cannot repair.
- NemoClaw installer cannot reach `www.nvidia.com` or npm registry.
- Sandbox starts but dashboard/API ports do not forward.
- Hermes starts outside the sandbox instead of through `nemohermes connect`.

## Why this order

The hackathon project depends on the runtime chain, not just API calls:

```text
Hermes → NemoClaw/OpenShell → Stripe
```

So NemoClaw readiness is the first hard dependency. Stripe should not be implemented until Hermes is demonstrably running inside NemoClaw.

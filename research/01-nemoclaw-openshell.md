# NemoClaw + OpenShell — Research Notes

**Primary sources:**
- NemoClaw: https://github.com/NVIDIA/NemoClaw (Apache 2.0, alpha)
- OpenShell: https://github.com/nvidia/openshell (Apache 2.0, alpha)
- Docs: https://docs.nvidia.com/nemoclaw/latest/, https://docs.nvidia.com/openshell/latest/

## TL;DR for Hackathon

The stack is **three layers**, and Hermes sits on top:

```
┌──────────────────────────────────────────┐
│ Agent (Hermes, OpenClaw, Claude, Codex)  │
├──────────────────────────────────────────┤
│ NemoClaw     ← "reference stack",       │
│                CLI (`nemoclaw onboard`)  │
├──────────────────────────────────────────┤
│ OpenShell    ← kernel sandbox +         │
│                policy engine +           │
│                privacy router +          │
│                provider vault            │
├──────────────────────────────────────────┤
│ Hardware (host GPU, DGX, etc.)           │
└──────────────────────────────────────────┘
```

## Key Facts

### OpenShell (the security primitive)

- **Status:** Alpha. "Single-player mode." Not enterprise-ready.
- **Install:** `curl -LsSf https://raw.githubusercontent.com/NVIDIA/OpenShell/main/install.sh | sh` or `uv tool install openshell`
- **Host:** macOS, Windows+WSL2, Linux
- **Runtime:** Docker, Podman, MicroVM, Kubernetes (experimental Helm chart)
- **Four protection layers:** filesystem (locked), network (hot-reloadable), process (locked), inference (hot-reloadable)
- **Privacy Router:** strips caller credentials, injects backend credentials, forwards to managed model — sensitive context stays on sandbox compute
- **Providers:** named credential bundles injected as env vars at runtime; never on disk
- **Policy engine:** declarative YAML, L7 HTTP method+path aware
- **Network policy demo (from README):**
  - Sandbox by default has minimal outbound → curl returns 403
  - Apply read-only GitHub API policy → GET allowed, POST blocked
  - Hot-reload via `openshell policy set`
- **GPU support:** Experimental. Needs NVIDIA Container Toolkit on host.

### NemoClaw (the packaging layer)

- **Status:** Alpha. Best-effort community support.
- **Hermes wiring:** `NEMOCLAW_AGENT=hermes` env var OR `nemohermes` alias after install
- **What it adds over OpenShell alone:** guided onboarding, hardened blueprint, routed inference, lifecycle CLI
- **Supported agents:** OpenClaw (default), Hermes

### What this means for the hackathon

- ✅ **OpenShell gives Stripe credentials a safe home.** Provider injection + privacy router = the agent can use real Stripe keys without them leaking to disk or to the wrong inference backend. This is the right way to demo "agents that spend."
- ✅ **Network policy = guardrails for autonomous spend.** We can write a YAML policy that allows only `POST https://api.stripe.com/v1/charges` for amounts under $X — agent physically cannot exceed it.
- ⚠️ **Alpha software.** "Expect rough edges." Demo locally, not on a stranger's machine.
- ⚠️ **Hermes wiring is via env var, not native.** The NemoClaw CLI launches the agent — we don't refactor Hermes to run inside it.

## Caveats / Open Questions

1. Does NemoClaw auto-detect a local Hermes install, or do we need to install Hermes separately? (Not yet confirmed — would need docs.nvidia.com/nemoclaw/latest/get-started/quickstart-hermes.html walkthrough)
2. Nemotron 3 Ultra — where does it fit? Most likely via OpenShell's `inference.local` or `privacy router` config pointing at Nemotron endpoint. Need to confirm.
3. Hardware prize is **DGX Spark** — the actual build doesn't need DGX to demo, but winning it implies we'll run locally on it later.
# Handoff — Phase A+B+C Verified, Phase D (Polish) Remaining

Date: 2026-06-19
Session: Full execution of Phases A, B, and partial C

## Summary

**The Hermes Shopper agent works end-to-end inside the NemoClaw sandbox.** A user sends a shopping request → Hermes loads the `shopper` skill → calls Python tool scripts → reaches the ACP server on the host → creates real Stripe test-mode charges → generates an audit report. All from inside the sandbox.

## What's proven

| Phase | Status | Evidence |
|---|---|---|
| A — Skill creation | ✅ Complete | 6 files in `src/hermes-skills/shopper/`, all 4 scripts tested on host |
| B — Sandbox install | ✅ Complete | Skill deployed, network policy applied, all 4 scripts tested from inside sandbox via `nemohermes exec` |
| C — Conversational flow | ✅ Verified | Full purchase flow: search → policy → buy → audit. Real Stripe PI `pi_3TjzL25E7lKmUZpe1136jETW` succeeded from inside sandbox |
| D — Polish | ⚠️ Remaining | Skill autoload, conversational UI, policy enforcement tests, demo recording |

## Real Stripe charges created this session

| PI ID | Amount | Source |
|---|---|---|
| `pi_3Tjyr55E7lKmUZpe0pFkJNXI` | RM89.00 | Phase A host test |
| `pi_3TjzDK5E7lKmUZpe0Vex6sGb` | RM89.00 | Phase B sandbox test |
| `pi_3TjzL25E7lKmUZpe1136jETW` | RM89.00 | Phase C full flow via Hermes agent |

All in test mode — refund from Stripe Dashboard.

## Critical infrastructure knowledge

1. **ACP server must run on Windows host** (not WSL2) — `host.openshell.internal` from Docker container points to Windows
2. **ACP server must bind to `0.0.0.0`** and use **HTTP/1.1 + Content-Length** — OpenShell proxy returns empty bodies for HTTP/1.0
3. **Custom network policy** needs `protocol: rest`, `enforcement: enforce`, `allowed_ips` (SSRF guard), and `rules` — see `config/nemoclaw-policy-acp.yaml`
4. **`--skills shopper`** flag required to load the skill — free-tier model doesn't auto-detect skill relevance
5. **`--yolo`** flag auto-approves tool calls — needed for non-interactive (`-z`) execution

## Phase D remaining work

1. **Skill autoload**: Configure Hermes inside the sandbox to auto-load `shopper` skill on shopping-related queries (see `hermes-skill-autoload` skill). Currently requires `--skills shopper` flag.
2. **Conversational UI**: Test `hermes dashboard` inside the sandbox for a web UI, or use `hermes chat --skills shopper --yolo` for interactive CLI.
3. **Policy enforcement tests**: Test overspend blocking (RM600 keyboard should be blocked by consumer policy) and non-whitelisted network blocking (Shopee search should be blocked by NemoClaw).
4. **Demo recording**: Record the full flow through the UI, 60-90 seconds.
5. **README update**: Remove "Known issues" about deterministic agent — it's a real LLM agent now.

## Quick start for Phase D

```bash
# 1. Start ACP server on Windows host
cd F:/HermesVision/NousHackathon
ACP_HOST=0.0.0.0 python src/merchant/acp_server.py &

# 2. Test from inside sandbox (one-shot)
wsl.exe -d Ubuntu -- bash -lc 'nemohermes nous-hackathon-hermes exec --timeout 120 -- bash -c "hermes -z \"Buy me the cheapest keyboard, consumer mode\" --skills shopper --yolo"'

# 3. Test interactive chat
wsl.exe -d Ubuntu -- bash -lc 'nemohermes nous-hackathon-hermes connect'
# Inside sandbox: hermes chat --skills shopper --yolo

# 4. Test dashboard (if available)
wsl.exe -d Ubuntu -- bash -lc 'nemohermes nous-hackathon-hermes exec -- hermes dashboard'
```

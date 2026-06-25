# Handoff — Plan 08 Complete, Plan 09 Phase A Starting

Date: 2026-06-19
Author: MiniMax-M3 (housekeeping session)
Session context: post-Stripe-integration verification, README/memory cleanup
Next session: start `plans/09-full-agent-integration.md` Phase A

## What's done

Plan 08 (Stripe test-mode integration) is **complete and verified working**:

- `src/merchant/acp_server.py` — real `stripe` Python SDK, loads `STRIPE_SECRET_KEY` from `.env`, refuses to boot without `sk_test_` prefix
- `src/core/agent.py` — captures real PaymentIntent IDs in audit output
- `.env` (project root) — `STRIPE_SECRET_KEY` present (test mode)
- `docs/audit_20260619_164043.md` and `docs/audit_20260619_164027.md` — latest pair shows real `pi_3Tjxyj5E7lKmUZpe0oJ6UmMs` succeeded, MYR 4,450.00, RM89.00 keyboard × 50 units, policy auto-approved
- `.venv/` — created today, `stripe>=8.0,<10.0` installed
- 6 audit files total (3 consumer + 3 enterprise pairs across sessions 02:06, 16:10, 16:40)

## Active plan

`plans/09-full-agent-integration.md` — created today 17:15. Marked plan 08 as "Predecessor: completed". 4 phases:

| Phase | Scope | ETA |
|---|---|---|
| A | Create `shopper` skill (SKILL.md + 4 tool scripts) | 3-4 h |
| B | Install skill into NemoHermes sandbox | 1-2 h |
| C | Conversational flow through Hermes dashboard (port 18789) | 2-3 h |
| D | Polish | 2-3 h |

Hackathon deadline: 2026-06-30 (11 days).

## Phase A starting state

**Skill location per plan 09:** `src/hermes-skills/shopper/` — **does not exist yet**, must be created.

**Tool scripts to write** (all standalone Python, stdlib only):

| Script | Args | Calls |
|---|---|---|
| `search_products.py` | `--query`, `--category`, `--budget` | `GET host.docker.internal:8081/acp/feed/products?q=...` |
| `buy_product.py` | `--product-id`, `--variant-id`, `--quantity` | `POST /acp/checkout_sessions` + `POST /complete` |
| `check_policy.py` | `--mode consumer\|enterprise`, `--amount` | local `BudgetPolicy.check()` |
| `get_audit.py` | `--order-id`, `--mode`, `--query` | `GET /acp/orders/{id}`, write markdown to `docs/audit_*.md` |

## Environment (verified)

- WSL Ubuntu Python 3.14.4 at `/usr/bin/python3` — **no pip by default**, bootstrap with `get-pip.py --break-system-packages --user` (already done for host `.venv/`)
- Active sandbox: `nous-hackathon-hermes` (Ready, Phase B+C need it healthy)
- Sandbox model: `stepfun/step-3.7-flash:free` (hermes-provider)
- Sandbox policies: Balanced + github preset, **default mutable perms** — flag for Phase B decision (lock down for demo? leave mutable?)
- Sandbox ports: dashboard `18789`, OpenAI-compatible API `8642`, ACP merchant host `8081`
- `host.docker.internal:8081` from inside sandbox → ACP server on Windows host

## Housekeeping done this session

- ✅ Memory entry `NemoHermes (2026-06-19)` → updated to `NemoHermes (2026-06-19/20)` with current model, port 8081, plan 09 status
- ✅ README line 82: `nvidia/nemotron-3-ultra:free` → `stepfun/step-3.7-flash:free` (free tier, hermes-provider inside NemoClaw sandbox)
- ✅ README line 296: rewritten Hermes Provider note to reflect current sandbox-up state and plan 09 Phase A
- ⚠️ README line 295 (NemoClaw sandbox runtime / gRPC-HTTP2 issue) **not touched** — possibly stale now that sandbox is Phase: Ready. Verify before demo recording.
- ⚠️ `plans/08` still references port 8080 (actual is 8081). Plan 09 supersedes; consider patching 08 to mark port correction or just leave as historical.

## Related skills (use these)

- `~/.hermes/skills/devops/nemoclaw-installer/SKILL.md` (updated today 16:44, 284 lines) — install/configure/debug NemoClaw
  - `references/stripe-test-mode-integration.md` (new, 138 lines) — Python 3.14 pip bootstrap, `.env` loading pattern, Hermes masking pitfalls
  - `references/policy-tiers.md` — Balanced vs strict preset details (relevant for Phase B sandbox policy decision)
  - `references/wsl-windows-host.md` — Docker Desktop + WSL2 networking (relevant to whether Phase A tools can reach `host.docker.internal:8081`)

## Open decisions for Phase A

1. **Skill install location**: plan 09 says `src/hermes-skills/shopper/` (project-side). Alternative: install as a real Hermes skill under `~/.hermes/skills/shopper/` so it loads automatically. The project-side path makes it portable with the repo; the user-side path makes it visible to the active profile.
2. **Tool protocol**: scripts use stdlib `urllib.request` to match existing code style. Plan 09 confirms this. Don't introduce `requests` as a dep unless necessary.
3. **`host.docker.internal` from inside sandbox**: works on Docker Desktop + WSL2. Confirm with a one-liner from inside the sandbox before writing all 4 scripts (`docker exec <sandbox> curl -sf host.docker.internal:8081/.well-known/acp.json`).

## Quick start for next session

```bash
# 1. Verify sandbox is healthy (5 sec)
nemohermes nous-hackathon-hermes status

# 2. Verify ACP server still up
curl -sf http://127.0.0.1:8081/.well-known/acp.json | head

# 3. From inside sandbox, verify host.docker.internal reachable
wsl.exe -d Ubuntu -- docker exec <sandbox-id> curl -sf host.docker.internal:8081/.well-known/acp.json | head

# 4. Then read plans/09-full-agent-integration.md Phase A in full and start writing the skill
```

If any of those fail, fix before starting Phase A — the skill scripts depend on the network path working.

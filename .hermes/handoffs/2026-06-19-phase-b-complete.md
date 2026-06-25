# Handoff — Phase B Complete, Phase C Starting

Date: 2026-06-19
Session: Phase B execution (sandbox install + network policy + end-to-end test)
Next: Phase C — Conversational flow through Hermes dashboard

## Phase A + B — Both Complete ✅

### Phase A (skill creation)
- `src/hermes-skills/shopper/` — 6 files (SKILL.md + 4 scripts + product_catalog.md)
- All 4 scripts tested on host with real Stripe charges

### Phase B (sandbox installation)
- Skill deployed to sandbox via `nemohermes skill install` → `/sandbox/.hermes/skills/shopper/`
- Custom network policy `acp-merchant` applied (policy version 8)
- All 4 scripts tested from inside sandbox via `nemohermes exec`
- Real Stripe PI `pi_3TjzDK5E7lKmUZpe0Vex6sGb` succeeded from inside sandbox

## Critical infrastructure fixes (Phase B)

1. **ACP server patched**: HTTP/1.1 + Content-Length (was HTTP/1.0, proxy returned empty bodies)
2. **ACP server binds to `0.0.0.0`**: Must listen on all interfaces, not just localhost
3. **ACP server runs on Windows host** (not WSL2): `host.openshell.internal` points to Windows, not WSL2
4. **Custom network policy**: `protocol: rest` + `enforcement: enforce` + `allowed_ips` (SSRF guard) + `rules`
5. **Script defaults**: `ACP_HOST` defaults to `host.openshell.internal` (not `127.0.0.1`)

## Current running state

- **ACP server**: Running on Windows host, `ACP_HOST=0.0.0.0 python src/merchant/acp_server.py` (background process)
- **Sandbox**: `nous-hackathon-hermes` Phase: Ready, policy version 8
- **Skill**: Installed at `/sandbox/.hermes/skills/shopper/` inside sandbox
- **Stripe**: Test mode, charges landing in dashboard

## Phase C — What's next

Phase C = conversational flow through the Hermes dashboard (port 18789). The user opens the dashboard in a browser, types a shopping request, and Hermes (running inside the sandbox with the `shopper` skill) has a real conversation, calls the tool scripts, and completes a purchase.

### Steps for Phase C

1. **Restart the agent gateway** so the `shopper` skill is picked up:
   ```bash
   nemohermes nous-hackathon-hermes recover
   ```
   Or check if the skill auto-loads.

2. **Open the dashboard**: `http://127.0.0.1:18789/`

3. **Test the conversation**: Type "I want to buy a keyboard under RM200"

4. **Expected flow**:
   - Hermes loads `shopper` skill
   - Calls `search_products.py --query "keyboard" --budget 20000`
   - Presents results, asks clarifying questions
   - Calls `check_policy.py --mode consumer --amount 8900`
   - Asks for confirmation
   - Calls `buy_product.py` → real Stripe charge
   - Calls `get_audit.py` → audit report

5. **Model concern**: `stepfun/step-3.7-flash:free` is a free-tier model. It may need very explicit SKILL.md instructions for reliable tool calling. If it struggles, consider upgrading via `nemohermes inference set --model <smarter> --provider hermes-provider`.

### Phase C success bar
- Conversational flow works through the dashboard
- Hermes makes real tool calls (visible in logs)
- Budget policy actually blocks overspend
- Full purchase completes with real Stripe PI

## Key files for Phase C

| File | Location | Purpose |
|---|---|---|
| `plans/09-full-agent-integration.md` | `F:/HermesVision/NousHackathon/plans/` | Master plan, Phase C section at line 229 |
| `src/hermes-skills/shopper/SKILL.md` | Project + `/sandbox/.hermes/skills/shopper/` | System prompt for Hermes |
| `config/nemoclaw-policy-acp.yaml` | `F:/HermesVision/NousHackathon/config/` | Network policy (already applied) |
| `src/merchant/acp_server.py` | `F:/HermesVision/NousHackathon/src/merchant/` | ACP server (must be running on Windows host) |

## Quick start for Phase C

```bash
# 1. Ensure ACP server is running on Windows host
cd F:/HermesVision/NousHackathon
ACP_HOST=0.0.0.0 python src/merchant/acp_server.py &

# 2. Restart sandbox gateway to pick up the skill
wsl.exe -d Ubuntu -- bash -lc 'nemohermes nous-hackathon-hermes recover'

# 3. Get dashboard URL
wsl.exe -d Ubuntu -- bash -lc 'nemohermes nous-hackathon-hermes dashboard-url --quiet'

# 4. Open the URL in a browser and test the conversation
```

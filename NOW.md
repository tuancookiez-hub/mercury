# NousHackathon NOW — Nous Market / NemoClaw ACP Exchange

## Current State

**Intent-driven buyer UI landed.** Scenario buttons removed, replaced with natural-language intent parsing. User types "I want apples, raw chicken, beef, and a lightbulb" → LLM builds editable cart with quantities defaulting to 1 → user adjusts +/- → checkout.

```bash
cd F:/HermesVision/NousHackathon
python scripts/supervisor.py start
```

Process supervisor is now the canonical way to manage the stack (replaces fragile `python scripts/orchestrator_start.py` which still exists for compare/rollback).

## What shipped this turn

1. **Process supervisor** (`scripts/supervisor.py`, 280 LOC) — PID tracking, health probes every 5s, auto-restart with bounded retries (3 per 10 min), structured JSON logs, single-command `start`/`stop`/`status`/`restart`.
2. **Intent parsing backend** (`_parse_intent`, `/api/intent`) — takes raw user prompt, LLM matches against 203-product catalog, defaults quantities to 1 when unspecified, returns validated cart.
3. **Editable cart UI** — renderCart now shows +/- controls per item, live quantity updates, total recalculation.
4. **Scenario buttons removed** — replaced with "just tell me what you need" hint.
5. **Plan documents** — `plans/nous-market-product-rebuild.md` (full roadmap) + `plans/lessons-from-cortex-governor.md` (Cerebro Cyber Solutions comparison analysis) live.

## Verified Working (from session start, unchanged)

- Merchant: `Nous Market` (bobs-pc-parts), 203 products, 5 warehouses, 10 categories.
- Buyer dashboard: `http://127.0.0.1:8095`.
- Merchant dashboard: `http://127.0.0.1:8096`.
- **Single-cart checkout**: one Stripe PaymentIntent, one parent order, N child orders by warehouse (~1.5s end-to-end).
- Multi-warehouse splitting and HMAC-signed offer chain.

## Strategic decisions captured (this turn, awaiting Tuna's final direction)

1. **AI-first vs AI-enhanced**: Project is AI-first (Hermes operates, human approves). Buyer dashboard is a feed of completed/pending AI actions; "browse manually" exists as an escape hatch.
2. **Scope**: 3 separate sandboxes (Hermes buyer, Shop agent, Warehouse/Supplier agent) not 2 sandboxes with role-switching. Tuna's machine (32GB RAM, RTX 3070, 5600X) has plenty of headroom.
3. **Realness > scope**: Per hackathon judge feedback, "real" demo = higher win chance. Scenario buttons killed for that reason.
4. **Cortex Governor comparison**: Same stack (NemoClaw + Hermes + Stripe + audit), narrower claim (spend control for one agent). Our claim is bigger (multi-agent commerce via ACP) but our proof is messier. Tightening the proof is the next priority.
5. **Upstream > downstream**: Real innovation is merchant-to-warehouse ACP loop (same protocol both directions), not the buyer UX. Buyers are commodity; the supply-chain protocol is what NVIDIA/Stripe would fund.
6. **No time pressure**: Build proper, grow together, no hackathon-theater shortcuts.

## Open questions (awaiting answers before next build)

1. **Product name & brand** — "Nous Market" keep or placeholder? Keep current visual brand (Antón/Playfair/Inter + dark navy), or redesign?
2. **AI identity** — Keep "NemoHermes" and "Bob" as user-facing names, or rename?
3. **Auth** — Email+password? Magic link? Anonymous sessions with "name me" first-visit?
4. **Deployment target** — Single Linux box? Docker Compose? K8s (overkill)?
5. **Catalog theme** — 203 PC parts products is a weird *supermarket*. Keep PC parts theme (rebrand as "Nous Hardware Store") or swap to real grocery data? This affects every screenshot and demo.
6. **Demo mode toggle** — Keep a clearly-labeled "Demo mode" for judge presentations, or gone entirely?
7. **Phase 1 priority** — Split monolith (foundation) or build new UX from scratch (faster to ship, old code rots)?

## Next steps (in order of realness-per-hour)

- **Buyer identity** — Name/identity prompt on first visit (~30 min)
- **Visible Hermes traces** — Every cart shows "Hermes processed in 1.3s" badge (~30 min)
- **Live activity indicators** — "3 orders in last hour" tickers on both dashboards (~20 min)
- **Graceful error handling** — No more silent exit-code-1 deaths (~20 min)
- **Upstream agent probes** — Run 3-probe sequence on Shop/Supplier agents to validate the ACP-both-directions claim (evidence for judges)

## Stack topology

```
[supervisor.py] — manages lifecycle of all below
    ├── [merchant sandbox container] — registry :8090, ACP server :8081, merchant agent :8083
    ├── [buyer sandbox container] — Hermes agent bridge
    ├── [buyer dashboard] — :8095 (Python http.server, embedded HTML/CSS/JS)
    └── [merchant dashboard] — :8096 (same pattern)
```

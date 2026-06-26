# NousHackathon — Handoff (updated after intent-cart feature)

**Last action:** Added natural-language intent parsing to buyer dashboard.

## What ships next (priority order)

1. **Verify intent flow E2E** — type request → cart shows → quantities editable → checkout works
2. **Visible AI traces** — show "Hermes parsed in 1.2s" badge so judges see the AI working
3. **Upstream restock demo** — merchant auto-orders from supplier when stock low (same ACP protocol both directions)

## Known issues

- Buyer dashboard occasionally throws `ConnectionAbortedError` when browser disconnects mid-request. Not a bug, just needs graceful handling. Add try/except around `_send_json()` calls.
- First intent parse can be slow (10-20s) — catalog fetch + LLM call. Consider caching catalog for 5 min.

## Files modified this turn

- `src/hermes-skills/shopper/scripts/buyer_dashboard.py` (+157 lines: `_parse_intent()`, `/api/intent` endpoint, editable cart JS)
- `scripts/supervisor.py` (new, 280 lines: process management)
- `NOW.md` (updated to reflect current state)

## Next session starts here

1. User tests the intent→cart→checkout flow at http://127.0.0.1:8095
2. If it breaks: check logs at scripts/logs/ (supervisor writes structured JSON there)
3. If it works: move to visible AI traces, then upstream restock demo

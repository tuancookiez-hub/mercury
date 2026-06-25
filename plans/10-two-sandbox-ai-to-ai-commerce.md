# Plan: Two-Sandbox AI-to-AI ACP Commerce

**Date:** 2026-06-20
**Project:** NousHackathon — Hermes Shopper
**Theme:** Accelerated Business
**Goal:** Build a working demo where a NemoHermes buyer agent and a NemoHermes merchant agent transact over the Agentic Commerce Protocol (ACP).

## Vision

Most hackathon projects show one AI agent buying from a hardcoded merchant. We will show both sides of the transaction as AI agents in separate NemoClaw sandboxes:

- **Buyer agent** discovers merchants via ACP, compares products, enforces budget policy, and completes a Stripe checkout.
- **Merchant agent** exposes ACP endpoints, manages a catalog, creates Stripe checkout sessions, and confirms orders.

This demonstrates the future of AI-to-AI commerce: autonomous, policy-controlled, sandboxed, and auditable.

## Architecture

```
Host Windows machine
├── Registry (host: localhost:8090)
│   └── Tracks merchants and exposes discovery endpoints
├── Sandbox: nous-hackathon-merchant
│   ├── ACP server skill (acp_server.py)
│   ├── Catalog manager skill
│   ├── Order handler skill
│   └── Stripe API (test mode)
└── Sandbox: nous-hackathon-buyer
    ├── Discover merchants skill
    ├── Search/compare products skill
    ├── Check policy skill
    ├── Buy product skill
    ├── Confirm order skill
    └── Get audit skill
```

## ACP Protocol (merchant exposes)

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/.well-known/acp.json` | Discovery document |
| GET | `/acp/products` | Product feed |
| GET | `/acp/products/{id}` | Single product |
| POST | `/acp/checkout_sessions` | Create checkout session |
| GET | `/acp/checkout_sessions/{id}` | Get checkout status |
| POST | `/acp/webhooks/stripe` | Stripe payment webhook |
| GET | `/acp/orders` | Order history |
| GET | `/acp/orders/{id}` | Single order |

## Buyer agent flow

1. User asks: "I need a keyboard under RM200"
2. Buyer queries registry for available merchants
3. Buyer fetches ACP discovery from each merchant
4. Buyer searches products across all merchants
5. Buyer compares prices and features
6. Buyer checks policy: budget, category, approval threshold
7. Buyer selects best product
8. Buyer POSTs to merchant ACP: create checkout session
9. Merchant validates product, stock, min order
10. Merchant calls Stripe API (test mode) to create checkout URL
11. Merchant returns Stripe checkout URL to buyer
12. Buyer presents URL to user
13. User pays with Stripe test card
14. Stripe webhook hits merchant
15. Merchant confirms order in its database
16. Buyer polls confirmation via ACP
17. Buyer generates audit report

## Files to create or modify

### New files

- `src/registry/main.py` — merchant registry service
- `src/registry/Dockerfile` — optional container for registry
- `src/hermes-skills/merchant/` — merchant skill package
  - `SKILL.md` — merchant skill definition
  - `scripts/acp_server.py` — ACP HTTP server
  - `scripts/catalog_manager.py` — manage products
  - `scripts/order_handler.py` — handle checkout and orders
- `src/hermes-skills/merchants/bobs-pc-parts/` — first merchant data
  - `products.json`
  - `logo.txt`
- `src/hermes-skills/merchants/alices-office-supplies/` — second merchant data
  - `products.json`
  - `logo.txt`
- `src/dashboard/` — simple merchant dashboard (HTML/JS or terminal)
- `config/nemoclaw-policy-merchant.yaml` — merchant sandbox policy
- `config/nemoclaw-policy-buyer.yaml` — updated buyer sandbox policy
- `scripts/demo.sh` — scripted demo flow
- `plans/10-two-sandbox-ai-to-ai-commerce.md` — this plan
- `README.md` — update to match new architecture

### Modified files

- `src/hermes-skills/shopper/scripts/search_products.py` — search across multiple merchants
- `src/hermes-skills/shopper/scripts/discover_merchants.py` — new discovery step
- `src/hermes-skills/shopper/scripts/compare_products.py` — new comparison step
- `src/hermes-skills/shopper/scripts/buy_product.py` — use merchant ACP checkout
- `src/hermes-skills/shopper/scripts/confirm_order.py` — poll merchant ACP
- `src/hermes-skills/shopper/SKILL.md` — update buyer persona and instructions
- `src/merchant/acp_server.py` — refactor into merchant skill or keep as reference
- `README.md` — reframe as AI-to-AI commerce platform
- `plans/09-full-agent-integration.md` — mark as superseded and link to new plan

## Network policies

### Buyer sandbox policy

Allow buyer to reach:
- Registry: `host.docker.internal:8090`
- Merchant ACP endpoints: `host.docker.internal:8081` (Bob), `host.docker.internal:8082` (Alice)
- Local inference: `inference.local:443`

### Merchant sandbox policy

Allow merchant to reach:
- Stripe API: `api.stripe.com:443`
- Local inference: `inference.local:443`
- Registry: `host.docker.internal:8090` (optional, for registration)
- Block everything else

## Stripe isolation

- Each merchant has its own Stripe test account and secret key (Bob and Alice use separate keys).
- Stripe keys are injected as environment variables, not stored in code.
- Buyer never calls Stripe directly. Buyer only calls merchant ACP.
- Webhook endpoint is per-merchant: `/acp/webhooks/stripe`.

## Demo merchants

### Bob's PC Parts

- Category: electronics
- Products: keyboards, mice, monitors, USB hubs
- Example: Redragon K552 mechanical keyboard, RM89

### Alice's Office Supplies

- Category: office supplies
- Products: pens, notebooks, standing desks, chairs
- Example: ergonomic chair, RM450

## Demo script

```bash
# 1. Start registry
python src/registry/main.py

# 2. Start merchant sandbox
nemohermes start nous-hackathon-merchant

# 3. Start buyer sandbox
nemohermes start nous-hackathon-buyer

# 4. In buyer: ask for a keyboard
"I need a keyboard under RM200"

# 5. Show merchant dashboard
# 6. Show buyer audit report
```

## Success criteria

- [ ] Buyer can discover at least two merchants via registry
- [ ] Buyer can search products across merchants
- [ ] Buyer can compare prices and select best option
- [ ] Policy check runs before purchase
- [ ] Stripe checkout is created and paid with test card
- [ ] Order is confirmed on both sides
- [ ] Audit report is generated
- [ ] Demo runs in under 5 minutes
- [ ] README and plan are updated

## Risks and mitigations

| Risk | Mitigation |
|------|------------|
| Two sandboxes too heavy for Windows | Start with one merchant; keep Python fallback |
| Cross-sandbox networking blocked | Use `host.docker.internal` and explicit port forwarding |
| Merchant can't call Stripe from sandbox | Add stripe.com to merchant network policy |
| Demo complexity | Script every step in `scripts/demo.sh` |
| Time constraint | Build one merchant first, add second only if time allows |

## Open questions (answered where known)

1. Can two NemoHermes sandboxes run stably on this Windows machine simultaneously? **Unknown — assume yes until proven otherwise.**
2. Does `host.docker.internal` work from inside OpenShell sandboxes on Windows? **Yes — verified 2026-06-20. A sandbox reached `http://host.docker.internal:8081/.well-known/acp.json`.**
3. Should the merchant also expose buyer-facing ACP endpoints (symmetric ACP)? **No for Phase 1. Buyer is ACP client; merchant is ACP server. Symmetric ACP can be added later.**
4. Should the registry live in a sandbox or on the host? **Host process for simplicity. Sandbox isolation is unnecessary for a registry that only points to host-routed merchants.**
5. How do we handle per-merchant Stripe webhook setup in test mode? **Use Stripe CLI webhook forwarding or Stripe Dashboard test webhook endpoints. Each merchant registers its own `/acp/webhooks/stripe` URL.**

## Next steps

1. Create merchant registry (`src/registry/main.py`)
2. Create merchant ACP server skill
3. Spin up `nous-hackathon-merchant` sandbox and install skill
4. Update buyer skill to discover and compare merchants
5. Test single-merchant end-to-end
6. Add second merchant
7. Build dashboard and demo script
8. Update README and plans

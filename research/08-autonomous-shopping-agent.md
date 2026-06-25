# Autonomous Shopping Agent — Concept

Date: 2026-06-17

## The idea

Hermes becomes your personal shopping agent.

```text
User: "I have RM200, find me the cheapest mechanical keyboard + USB hub"
→ Hermes searches multiple sources
→ compares prices
→ finds lowest valid option
→ NemoClaw enforces budget limit
→ Hermes buys it via Stripe
→ User gets receipt + savings report
```

## Why this is the best hackathon angle

| Factor | Score |
|---|---|
| Theme alignment | **10/10** — agent literally SPENDS MONEY |
| NemoClaw visibility | **10/10** — budget policy, network whitelist, credential injection |
| Hermes visibility | **10/10** — search, compare, decide, execute |
| Stripe visibility | **10/10** — actual payment, receipt, audit trail |
| Zero human contact | **10/10** — fully automated |
| Demo compellingness | **10/10** — watching AI shop for you in real-time |
| Feasibility in 13 days | **7/10** — needs careful scoping |

## Demo flow

### 1. User input

```text
"Budget: RM200. Buy me the best mechanical keyboard I can find under RM150."
```

### 2. Hermes searches

Search multiple sources:

| Source | Method |
|---|---|
| Shopee | Web scrape / search |
| Lazada | Web scrape / search |
| Amazon MY | API or scrape |
| Generic Google Shopping | Search API |

### 3. Hermes compares

```text
Found 3 options:
1. Royal Kludge RK68 — RM95 (Shopee)
2. Redragon K552 — RM89 (Lazada)
3. Tecware Phantom — RM110 (Shopee)

Lowest: Redragon K552 at RM89 (Lazada)
Budget remaining: RM200 - RM89 = RM111
```

### 4. NemoClaw enforces policy

NemoClaw checks:

```text
✓ Purchase amount RM89 < budget RM200
✓ Network access to Shopee/Lazada allowed
✓ Stripe credentials injected at runtime
✓ No unauthorized endpoints accessed
```

### 5. Stripe executes payment

```text
PaymentIntent created: pi_3xyz123
Amount: RM89.00
Status: succeeded
Receipt: emailed
```

### 6. Final audit report

```text
=== Shopping Agent Report ===
Budget: RM200
Item: Redragon K552 Mechanical Keyboard
Source: Lazada
Price: RM89
Payment: Stripe (pi_3xyz123)
Remaining budget: RM111
Time: 2m 34s
Policy violations: 0
```

## Budget math

Starting RM200, buy multiple items:

| Item | Usual | Found | Source | Saved |
|---|---:|---:|---|---:|
| Mechanical Keyboard | RM150 | RM89 | Lazada | RM61 |
| USB-C Hub | RM45 | RM28 | Shopee | RM17 |
| Webcam 1080p | RM80 | RM55 | Shopee | RM25 |
| Mouse Pad XL | RM30 | RM18 | Shopee | RM12 |
| **Total** | **RM305** | **RM190** | — | **RM115 saved** |

Spent: RM190 out of RM200
Saved: RM115 vs retail

## NemoClaw policy example

```yaml
# nemoclaw-policy.yaml
network:
  allowed:
    - "*.shopee.com"
    - "*.lazada.com"
    - "*.stripe.com"
    - "api.stripe.com"
    - "*.amazon.com"
  blocked:
    - "*"

spend:
  max_per_transaction: RM200
  max_daily: RM500
  require_approval_above: RM150

credentials:
  - stripe_api_key        # injected at runtime, never stored
  - shopee_session        # injected if needed
```

## Risk: automated purchasing

Real automated purchasing on Shopee/Lazada has issues:

| Issue | Mitigation |
|---|---|
| Platform ToS | Use Stripe Connect / Link instead |
| CAPTCHA | NemoClaw can't solve CAPTCHAs |
| Account required | Use guest checkout or Stripe-backed stores |
| Delivery address | User pre-configures address in NemoClaw policy |
| Payment method | Stripe Link / virtual card |

## Safer MVP: Stripe-backed marketplace

Instead of scraping Shopee/Lazada directly, build a **Stripe-backed product catalog**:

1. Pre-load products with Stripe Price IDs
2. Hermes searches this catalog
3. Purchases via Stripe Checkout / PaymentIntent
4. Shows the "lowest price" comparison against external sources
5. Actual purchase goes through Stripe

This avoids scraping issues while still showing the full agent loop.

## Hackathon MVP scope

### Phase 1 — Working agent loop (days 1-5)

1. Product catalog with Stripe Price IDs
2. Hermes searches and compares
3. NemoClaw sandbox with budget policy
4. Stripe test-mode purchase
5. Audit report

### Phase 2 — Real search (days 6-10)

1. Add web search/scraping for external prices
2. Compare catalog vs external
3. Show savings calculation
4. Add multiple items per session

### Phase 3 — Polish (days 11-13)

1. Demo video
2. Documentation
3. Submission materials

## Why judges will love this

The demo video writes itself:

```text
[0:00] "I gave Hermes RM200 and a shopping list"
[0:05] Hermes searches multiple sources
[0:15] Hermes compares 12 options across 3 stores
[0:25] NemoClaw policy check — budget enforced
[0:30] Hermes selects best option
[0:35] Stripe checkout — payment processed
[0:45] Receipt + audit report generated
[0:55] "RM115 saved. 0 policy violations. 2 minutes."
```

That's a 60-second killer demo.

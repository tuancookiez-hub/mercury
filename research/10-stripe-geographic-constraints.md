# Stripe Geographic Constraints — Project Adjustment

Date: 2026-06-17

## User concern

The best consumer prices are in China (Taobao, JD, etc.), but Stripe cannot pay those merchants directly. Stripe is not available in mainland China for merchant accounts, and Chinese platforms use Alipay/WeChat Pay/UnionPay.

The user feels this makes the hackathon harder because the demo would need to use a payment rail that doesn't reach the cheapest merchants.

## Stripe geographic reality

| Region | Stripe status |
|---|---|
| Malaysia | Available since 2022 — merchants can accept payments |
| Mainland China | Not available — no merchant account creation for mainland Chinese businesses |
| Hong Kong | Available |
| Alipay / WeChat Pay | China-native, not integrated with Stripe directly |
| Taobao / JD direct | Don't accept Stripe — use Alipay, WeChat Pay, or bank transfer |
| International merchants | Most major global platforms accept Stripe (Amazon, Shopify, etc.) |

## Implication for the project

The autonomous shopping agent's "find the lowest price" loop is not blocked by the China/Stripe gap, but the "buy it" loop is.

For the hackathon, this is **a feature, not a bug**.

The strongest framing is:

> The agent finds the best price globally. When that merchant accepts Stripe, the agent buys. When it doesn't, the agent documents the gap and uses the best Stripe-accepting alternative — with NemoClaw enforcing the policy either way.

That shows:
- Geographic awareness
- Payment-rail routing intelligence
- Policy enforcement
- Real-world usefulness (not a contrived demo)

## Recommended approach: Option A + Option C

### Option A — Stripe test mode for the demo

For the 13-day hackathon window:

- Use Stripe test mode (no real money, no real geographic limits)
- Pre-load a product catalog with Stripe Price IDs
- Agent searches this catalog + shows reference prices from external sources
- Reference prices can include China, US, EU, MY, etc.
- Purchase goes through Stripe Checkout (test mode)
- The geographic gap doesn't matter for the demo flow

### Option C — China-aware comparison narrative

The agent shows:

```text
Best global price found: Taobao (China) at RM85
Best Stripe-reachable price: Amazon at RM120
Savings if Stripe was available: RM35
Decision: Buy from Amazon via Stripe (within NemoClaw policy)
```

The agent **knows** about the cheaper China price, **compares** it, and **explains** why it can't pay there.

That is a stronger demo than "bought from Amazon" because it shows the agent reasoning about real-world constraints.

## What the demo should NOT do

- Use real money on Chinese platforms
- Fake "I bought from Taobao" when it didn't
- Pretend Stripe reaches China
- Use stolen credentials or ToS-violating scrapers

## What the demo SHOULD do

- Use Stripe test mode
- Acknowledge China pricing in the comparison
- Show NemoClaw policy blocking non-Stripe endpoints
- Show the agent choosing the best Stripe-accepting option
- Make the geographic constraint part of the story

## NemoClaw policy for the project

```yaml
network:
  allowed:
    - "api.stripe.com"
    - "mcp.stripe.com"
    - "*.amazon.com"          # for price comparison
    - "*.shopee.com.my"       # for MY price comparison
    - "*.lazada.com.my"       # for MY price comparison
    - "search.brave.com"      # for external search
  blocked:
    - "*"
  
payment_rails:
  stripe:
    enabled: true
    max_per_transaction: RM500
  alipay:
    enabled: false            # NemoClaw blocks
  wechat_pay:
    enabled: false            # NemoClaw blocks
  unionpay:
    enabled: false            # NemoClaw blocks

credentials:
  - stripe_api_key            # injected at runtime only
```

This makes the China/Malaysia/Stripe constraint visible as a **policy decision**, not a hidden limitation.

## Updates to the architecture

The architecture plan should be updated to:

1. Explicitly state Stripe test mode is the demo path
2. Include "China price as comparison" in the audit report
3. Show NemoClaw blocking non-Stripe payment rails
4. Make the geographic awareness part of the agent's decision-making

## What this means for feasibility

The 13-day timeline is **still feasible**:

- Stripe test mode removes real-money risk
- Pre-loaded catalog removes scraping complexity
- The China price comparison is a narrative layer, not a technical blocker
- NemoClaw policy demo becomes more meaningful (blocking non-Stripe rails)

## What this means for the demo story

Better story, actually:

```text
"User gave Hermes RM200 and a shopping list.
 Hermes searched globally, found the cheapest price in China at RM85.
 But Stripe can't reach Chinese merchants, so NemoClaw policy blocked
 the non-Stripe payment rail. Hermes selected the best Stripe-accepting
 alternative at RM120 — and demonstrated the cost of geographic
 fragmentation. If the user opens an Alipay/WeChat rail, Hermes can
 route there under policy."
```

That's a **stronger** demo than "bought something on Amazon."

## Why this scoring helps

| Hackathon criterion | Impact |
|---|---|
| Usefulness | Higher — agent is geographically aware |
| Viability | Higher — Stripe test mode is reliable |
| Presentation | Higher — story is richer |
| Sponsor visibility | Higher — NemoClaw policy is more visible |

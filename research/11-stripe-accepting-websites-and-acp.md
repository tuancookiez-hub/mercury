# Stripe-Accepting Websites + Agentic Commerce Protocol Research

Date: 2026-06-19

## Critical discovery: Stripe Agentic Commerce Protocol (ACP)

Stripe has released the **Agentic Commerce Protocol (ACP)** — an open standard codeveloped with OpenAI for AI agents to buy things.

From Stripe's newsroom:

> "ChatGPT users in the United States can buy from Etsy merchants (and, soon, from Shopify merchants) in the chat using checkout powered by Stripe. Stripe releases the Agentic Commerce Protocol, an new, merchant-friendly open standard codeveloped with OpenAI."

> "ACP provides the standardization needed for businesses to participate in agentic commerce while preserving customer relationships and their existing systems. ACP is an open standard: businesses not processing with Stripe can still adopt it with their existing payment providers, and it works across AI agents."

This is **directly relevant** to our hackathon project. Stripe has already built infrastructure for exactly what we're doing: agents buying things through Stripe.

Source: https://stripe.com/newsroom/news/stripe-openai-instant-checkout

## Websites/platforms that use Stripe

### Tier 1 — Direct Stripe integration (best for demo)

| Platform | Stripe usage | Demo potential |
|---|---|---|
| **Stripe Products API** | Create our own catalog with Price IDs | Best — full control, test mode |
| **Stripe Checkout** | Hosted payment pages | Best — built by Stripe |
| **Etsy** | Stripe-powered checkout + ACP | Good — but US-only for ACP |
| **Shopify stores** | Stripe as payment processor (especially international) | Good — millions of stores |
| **Gumroad** | Stripe exclusively | Good — digital products |
| **Lemon Squeezy** | Stripe backend (Merchant of Record) | Good — digital products |

### Tier 2 — Uses Stripe but harder to demo

| Platform | Stripe usage | Issue |
|---|---|---|
| Target | Stripe for online checkout | Hard to automate |
| Squarespace | Stripe for commerce | Need a store |
| Wix | Supports Stripe | Need a store |
| BigCommerce | Supports Stripe | Need a store |
| WooCommerce | Stripe plugin | Need a WordPress site |

### Tier 3 — SaaS subscriptions (not shopping)

| Platform | Stripe usage |
|---|---|
| Slack | Stripe for billing |
| Notion | Stripe for subscriptions |
| Figma | Stripe for subscriptions |
| Patreon | Stripe for creator payouts |
| Kickstarter | Stripe for project funding |

### Does NOT use Stripe

| Platform | Payment system |
|---|---|
| Amazon | Amazon Pay (own system) |
| Shopee | ShopeePay / FPX / local gateways |
| Lazada | Lazada wallet / FPX / local gateways |
| Taobao/JD | Alipay / WeChat Pay |
| Google Play | Google Pay |

## Malaysia-specific Stripe reality

- Stripe is available in Malaysia since 2022
- Stripe processes credit cards, GrabPay in Malaysia
- Stripe does NOT support FPX or DuitNow (as of 2026-05)
- Shopify Payments is NOT available in Malaysia
- Malaysian Shopify stores use Stripe as a third-party gateway for international cards
- For local Malaysian payments, stores use Billplz, iPay88, HitPay, etc.

## Stripe Products API — the key to our demo

Stripe has a full **Products API** that lets you:

1. **Create products** with names, descriptions, images
2. **Create prices** for each product (one-time or recurring)
3. **Search products** using Stripe's Search Query Language
4. **Create Payment Links** for instant checkout
5. **Create Checkout Sessions** for hosted checkout pages
6. **Process payments** via PaymentIntents

API endpoints:
- `POST /v1/products` — create a product
- `GET /v1/products` — list all products
- `POST /v1/products/search` — search products
- `POST /v1/prices` — create a price for a product
- `POST /v1/payment_links` — create a payment link
- `POST /v1/checkout/sessions` — create a checkout session

This means we can build a **real product catalog inside Stripe itself**, and the agent can search and purchase from it using the Stripe API — no scraping needed.

## Recommended demo architecture

### Approach: Stripe-native catalog + external price comparison

```text
1. Pre-create 20-30 products in Stripe (test mode)
   - Keyboards, mice, USB hubs, webcams, etc.
   - Each with a Stripe Price ID

2. Hermes searches the Stripe catalog
   - Uses Stripe Products Search API
   - Compares prices across products

3. Hermes also checks external reference prices
   - Uses Brave Search or web scraping
   - Shows "cheaper on Shopee at RM85, but can't pay via Stripe"
   - Shows "best Stripe-accepting price: RM120"

4. Hermes creates a Checkout Session
   - Uses Stripe Checkout API
   - Customer pays via test card (4242 4242 4242 4242)

5. NemoClaw enforces policy
   - Budget limit
   - Network whitelist (api.stripe.com only)
   - Credential injection

6. Audit report generated
   - Product purchased
   - Price paid
   - Savings vs external reference
   - Policy compliance
```

### Why this is better than scraping real stores

| Approach | Pros | Cons |
|---|---|---|
| **Stripe catalog (recommended)** | Full control, real Stripe API, test mode, no ToS risk | Products are "our" catalog |
| Scraping Shopify stores | Real products, real prices | ToS risk, fragile, CAPTCHA |
| Scraping Shopee/Lazada | Real Malaysian prices | No Stripe, ToS risk |
| Etsy ACP | Real agentic commerce | US-only, limited control |

### Demo story

```text
"I gave Hermes RM200 and a shopping list.
 Hermes searched the Stripe product catalog,
 compared prices with external references (Shopee, Lazada),
 found the cheapest Stripe-accepting option,
 purchased via Stripe Checkout,
 and generated an audit report.
 NemoClaw enforced the budget and blocked non-Stripe endpoints."
```

## Stripe MCP integration

Hermes can use Stripe MCP to interact with the Stripe API:

```yaml
mcp_servers:
  stripe:
    url: "https://mcp.stripe.com"
    headers:
      Authorization: "Bearer rk_test_..."
    tools:
      exclude: [delete_customer, refund_payment]
```

Or use the `@stripe/mcp` npm package locally:

```bash
npx @stripe/mcp --api-key rk_test_...
```

This gives Hermes direct access to:
- Create/search products
- Create payment links
- Create checkout sessions
- Process payments
- List customers
- Manage invoices

## ACP — Agentic Commerce Protocol

Stripe's ACP is worth investigating further:

- Open standard for AI agents to buy things
- Codeveloped with OpenAI
- Currently works with Etsy merchants in ChatGPT
- Coming to Shopify merchants
- Works across AI agents (not just ChatGPT)
- Businesses not using Stripe can still adopt it

If we can implement ACP in our project, that would be a **major** differentiator:
- Shows we're using cutting-edge Stripe technology
- Demonstrates real agentic commerce
- Aligns perfectly with the hackathon theme
- Would impress judges who know about ACP

ACP documentation: https://docs.stripe.com/agentic-commerce

## ACP deep dive

### What ACP is

The Agentic Commerce Protocol (ACP) is an **open standard** created by **Stripe, OpenAI, and Meta** that defines how AI agents interact with businesses to complete purchases on behalf of buyers.

GitHub: https://github.com/agentic-commerce-protocol/agentic-commerce-protocol
Docs: https://docs.stripe.com/agentic-commerce/acp
Website: https://www.agenticcommerce.dev/

### ACP building blocks

1. **Agentic checkout** — Create, update, and complete checkout sessions with cart management, fulfillment options, and payment processing
2. **Cart and feed** — Browse product catalogs and manage shopping carts before checkout
3. **Delegate payment** — Securely pass payment tokens between buyers, agents, and businesses using payment handlers

### How ACP works (flow)

```text
1. Agent discovers products via ACP feed (product catalog endpoint)
2. Agent presents options to buyer
3. Buyer selects item
4. Agent creates ACP checkout session
5. Buyer provides payment (Shared Payment Token from Stripe)
6. Merchant redeems token via PaymentIntent
7. Webhooks notify agent of order status (confirmed, shipped, etc.)
8. Agent reports result to buyer
```

### Agentic Commerce Suite

Stripe also offers the **Agentic Commerce Suite** — a complete hosted solution:
- Dedicated hosted ACP endpoints
- Upload product catalog directly to Stripe
- Connect existing catalog from product syndicators
- Rolling out via Wix, WooCommerce, BigCommerce, Squarespace, commercetools
- Powered by Stripe Checkout Sessions API

### Already using ACP

- **Etsy** — live, buyers can purchase via ChatGPT
- **URBN brands** (Anthropologie, Free People, Urban Outfitters)
- **Shopify** — coming soon

### ACP + MCP

ACP works with MCP (Model Context Protocol). Businesses can publish their checkout configuration with a traditional API or MCP. This means **Hermes can use MCP to interact with ACP endpoints** — which is exactly the integration pattern Hermes already supports.

### Why this is a game-changer for our hackathon project

Instead of building "agent buys stuff with Stripe API", we build:

> **Hermes as an ACP-compatible shopping agent, sandboxed by NemoClaw, using Stripe's Agentic Commerce Protocol to discover and purchase from real merchants.**

This is:
1. Using Stripe's **newest, most cutting-edge technology**
2. Directly aligned with the hackathon theme
3. More technically sophisticated than a simple API wrapper
4. Shows we understand where Stripe is heading
5. NemoClaw becomes the security layer for ACP transactions
6. Hermes becomes an ACP-compatible agent (novel)

### Implementation approach

1. Set up a Stripe account (test mode)
2. Create products in Stripe with ACP-compatible endpoints
3. Configure Hermes to use ACP via MCP or direct API
4. NemoClaw sandbox enforces:
   - Only ACP endpoints allowed
   - Budget limits
   - Credential injection (Stripe API key)
5. Demo: Hermes discovers products, creates checkout, buyer pays, audit report generated

### GitHub repo for ACP

https://github.com/agentic-commerce-protocol/agentic-commerce-protocol

Contains:
- Full specification
- REST API examples
- Test examples
- Version history (date-based versioning YYYY-MM-DD)

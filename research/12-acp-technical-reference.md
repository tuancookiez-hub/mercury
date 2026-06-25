# ACP (Agentic Commerce Protocol) — Technical Reference

Date: 2026-06-19
Source: https://github.com/agentic-commerce-protocol/agentic-commerce-protocol
Latest spec version: 2026-04-17

## What ACP is

An open standard by Stripe + OpenAI + Meta for AI agents to buy things from businesses.

## ACP + MCP Binding

ACP maps to MCP tools — Hermes can use ACP natively via MCP:

| MCP Tool | REST Operation | Description |
|---|---|---|
| `create_checkout_session` | POST /checkout_sessions | Create a checkout session |
| `get_checkout_session` | GET /checkout_sessions/{id} | Get current state |
| `update_checkout_session` | POST /checkout_sessions/{id} | Update items/fulfillment |
| `complete_checkout_session` | POST /checkout_sessions/{id}/complete | Submit payment, finalize |
| `cancel_checkout_session` | POST /checkout_sessions/{id}/cancel | Cancel session |

## ACP Feed (Product Catalog)

Products have:
- `id` — unique product ID
- `title` — product name
- `description` — plain text description
- `url` — product page URL
- `media` — images (type, url, alt_text)
- `variants` — array of:
  - `id` — SKU ID
  - `title` — variant name
  - `price` — { amount: 1999, currency: "USD" } (cents)
  - `availability` — { available: bool, status: "in_stock" | "out_of_stock" }
  - `variant_options` — [{ name: "Color", value: "Red" }, { name: "Size", value: "Medium" }]
  - `seller` — { name: "Example Merchant" }
  - `marketplace` — { name: "Example Marketplace" }

Example product:
```json
{
  "id": "prod_classic_tee",
  "title": "Classic Tee",
  "description": { "plain": "A classic cotton tee with a soft feel and relaxed fit." },
  "url": "https://merchant.com/products/classic-tee",
  "media": [{ "type": "image", "url": "https://cdn.merchant.com/products/classic-tee/main.jpg", "alt_text": "Classic Tee front view" }],
  "variants": [{
    "id": "sku124-red-m",
    "title": "Classic Tee - Red / Medium",
    "price": { "amount": 1999, "currency": "USD" },
    "availability": { "available": true, "status": "in_stock" },
    "variant_options": [{ "name": "Color", "value": "Red" }, { "name": "Size", "value": "Medium" }],
    "seller": { "name": "Example Merchant" }
  }]
}
```

## ACP Checkout Flow

1. **Create checkout session** — agent sends line_items + fulfillment_details
2. **Get checkout session** — check status (ready_for_payment, etc.)
3. **Complete checkout** — submit payment via delegate payment

### Create checkout request (MCP):
```json
{
  "jsonrpc": "2.0",
  "method": "tools/call",
  "params": {
    "name": "create_checkout_session",
    "arguments": {
      "meta": { "api_version": "2026-04-17", "idempotency_key": "idem_..." },
      "payload": {
        "currency": "usd",
        "line_items": [{ "id": "item_123" }],
        "fulfillment_details": {
          "name": "John Doe",
          "email": "johndoe@example.com",
          "address": { "line_one": "1234 Chat Road", "city": "San Francisco", "state": "CA", "country": "US", "postal_code": "94131" }
        }
      }
    }
  }
}
```

### Response includes:
- `id` — checkout_session_123
- `status` — ready_for_payment
- `capabilities.payment.handlers` — available payment handlers (Stripe, etc.)
- `line_items` — with totals (base, discount, subtotal, tax, total)

## Delegate Payment

The buyer provides payment via a "payment handler" — the agent never sees the raw card.

Test card: `4242424242424242`, exp `11/2026`, CVC `223`

```json
{
  "payment_method": {
    "type": "card",
    "number": "4242424242424242",
    "exp_month": "11",
    "exp_year": "2026",
    "name": "Jane Doe",
    "cvc": "223"
  },
  "allowance": {
    "reason": "one_time",
    "max_amount": 2000,
    "currency": "usd",
    "checkout_session_id": "csn_01HV3P3XYZ9ABC",
    "merchant_id": "acme_store"
  }
}
```

Response: `{ "id": "vt_01J8Z3WXYZ9ABC" }` — payment token created.

## Discovery

Sellers advertise ACP support via:
```
GET /.well-known/acp.json
```

Returns:
- `protocol.supported_versions` — array of API versions
- `transports` — ["rest", "mcp"]
- Seller capabilities

## Multi-item checkout

Supports multiple line items with:
- Quantities
- Per-item tax calculation
- Discounts
- Subtotals and totals

## Implementation plan for Hermes Shopper

1. Build an ACP-compatible merchant server (acts as the "seller")
   - Serves product feed at `/acp/feed`
   - Handles checkout sessions at `/acp/checkout_sessions`
   - Handles delegate payment
   - Discovery at `/.well-known/acp.json`

2. Configure Hermes to use ACP via MCP
   - MCP server points to our ACP merchant endpoint
   - Hermes calls `create_checkout_session`, `complete_checkout_session`

3. NemoClaw enforces:
   - Network whitelist: only our ACP endpoint + Stripe API
   - Budget limits
   - Credential injection

4. For the demo:
   - We are both the seller (ACP merchant) and the buyer (agent)
   - Products are real in our catalog
   - Payments use Stripe test mode
   - This is a valid ACP implementation, not a mock

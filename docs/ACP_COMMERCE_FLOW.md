# ACP / Commerce Agent Flow — End-to-End Map

> Sources: `src/hermes-skills/`, `src/consumer/`, `src/merchant/`, `src/enterprise/`, `src/registry/`, `config/*.yaml`, `scripts/*`, `README.md`, `handoff.md`, `plans/10-two-sandbox-ai-to-ai-commerce.md`.
> Date: 2026-06-21.
> No message broker is used anywhere in the project — "queues" means the file-based request/response bridge plus the `BuyerDashboard → buyer_agent_bridge` in-sandbox pipe.

---

## 0. TL;DR

```
[User Browser] -> buyer_dashboard.py :8095
        |  (HTTP, file bridge through .tmp/)
        v
[Buyer sandbox 172.18.0.2]  buyer_agent_bridge.py  <--LLM via OpenShell proxy 10.200.0.1:3128
        |  calls in-process scripts + HTTP to merchant sandbox
        v
[Merchant sandbox 172.18.0.3]
        |--- :8090  src/registry/main.py                       (merchant registry)
        |--- :8081  acp_server.py   (Bob's PC Parts)           (ACP + Stripe per merchant)
        |--- :8082  acp_server.py   (Alice's Office Supplies)  (ACP + Stripe per merchant)
        |--- :8083  merchant_agent_bridge.py (Bob shop-owner LLM)
        |--- :8084  merchant_agent_bridge.py (Alice shop-owner LLM)
        |
        v
[External]  api.stripe.com  (PaymentIntent + pm_card_visa, test mode only)
```

Stripe and the LLM are the two integrations outside Hermes. **Only merchants talk to Stripe**; the buyer never holds a Stripe key. **Only the buyer sandbox reaches the OpenShell L7 proxy**; merchant LLM traffic is proxied back through the buyer sandbox.

---

## 1. Hermes skills — shopper vs merchant

Both skills live under `src/hermes-skills/` with a `SKILL.md` (YAML front-matter + persona) and `scripts/` directory. Each is loadable by a Hermes agent (NemoClaw-managed).

### 1.1 `src/hermes-skills/shopper/` (Buyer skill)

Front-matter: `name: shopper`, "Hermes Shopper agent for AI-to-AI ACP commerce."

| Script | Purpose | Calls |
|---|---|---|
| `scripts/discover_merchants.py` | Registry lookup + `/.well-known/acp.json` per merchant | GET `http://$REGISTRY_HOST:8090/merchants` and each `acp_url + /.well-known/acp.json` |
| `scripts/search_products.py` | Per-merchant feed query | GET `$acp_url/acp/feed/products?q=…&category=…` |
| `scripts/compare_products.py` | Cross-merchant rank by cheapest variant | `discover_merchants` + `search_products` logic in one pass; respects `--budget` |
| `scripts/check_policy.py` | Pure local budget gate | none (mirror of NemoClaw policy tables) |
| `scripts/buy_product.py` | Create ACP checkout, optionally auto-pay | POST `$acp_url/acp/checkout_sessions`; optional polling `…/{id}/status` |
| `scripts/confirm_order.py` | Poll until completed/expired/cancelled | GET `$acp_url/acp/checkout_sessions/{id}/status` |
| `scripts/get_audit.py` | Build markdown audit | GET `$acp_url/acp/orders/{id}`; writes `/tmp/audit_<ts>.md` (or `AUDIT_OUTPUT_DIR`) |
| `scripts/buyer_agent_bridge.py` | **The real entry point** — LLM agent loop orchestrating the above via OpenAI function-calling | subprocess to each script; HTTPS `POST https://inference.local/v1/chat/completions` via OpenShell proxy `http://10.200.0.1:3128` |
| `scripts/buyer_dashboard.py` | Host-side HTTP dashboard | exposed on `:8095`, file-bridges into buyer sandbox |

Hard rules in SKILL.md:
- Never buy without user confirmation.
- Never call Stripe directly — merchants do.
- All payments are Stripe **test mode** (`pm_card_visa`).
- NemoClaw policy blocks non-ACP merchants (Shopee, Lazada, etc.).

### 1.2 `src/hermes-skills/merchant/` (`acp-merchant` skill)

Front-matter: `name: acp-merchant`, version 1.0.

| Script | Purpose | Calls |
|---|---|---|
| `scripts/acp_server.py` | The full HTTP ACP server (parameterised by env). Hot-reloads `products.json` on mtime change. | Stripe SDK on `api.stripe.com:443`; SQLite at `data/acp_orders_<merchant>.db` |
| `scripts/catalog_manager.py` | List/search products from disk | reads `MERCHANT_PRODUCTS` JSON |
| `scripts/order_handler.py` | Look up / confirm orders | reads SQLite |
| `scripts/merchant_agent_bridge.py` | **Merchant LLM agent** — shop-owner assistant (catalog, analytics, inventory mutation). Runs `--serve` mode on `:8083` / `:8084`. | loopback HTTP to the same merchant's ACP server (`127.0.0.1:<port>`); LLM via the buyer sandbox's OpenShell proxy (see §4) |
| `scripts/combined_merchant_dashboard.py` | Host-side dashboard that merges both merchants | HTTP to `172.18.0.3:8081` and `:8082` |

Hard rules in SKILL.md:
- Never expose the Stripe secret key outside this sandbox.
- Never allow the buyer agent to call Stripe directly.
- Never modify product prices or inventory without explicit user confirmation (merchant LLM enforces this).
- Never confirm an order until Stripe confirms payment.

---

## 2. Consumer and merchant services (and how the scripts relate to them)

There are two parallel implementations:

### 2.1 New LLM-driven stack (the production one)

```
host:8095  buyer_dashboard.py           (file bridge to buyer sandbox)
host:8096  combined_merchant_dashboard.py  (HTTP to merchant sandbox)
buyer-sbx  buyer_agent_bridge.py        (LLM agent loop)
merch-sbx  merchant_agent_bridge.py     (LLM agent loop, per merchant)
merch-sbx  acp_server.py                (ACP + Stripe, per merchant)
merch-sbx  registry/main.py             (registry, single instance for both merchants)
```

All port numbers (production deployment):
- `:8095` buyer dashboard (host only)
- `:8096` combined merchant dashboard (host only)
- `:8090` registry (merchant sandbox, bound to `172.18.0.3`)
- `:8081` Bob's PC Parts ACP
- `:8082` Alice's Office Supplies ACP
- `:8083` Bob merchant agent (LLM UI)
- `:8084` Alice merchant agent (LLM UI)
- `:8095/8096` only published on host; merchant ports are sandbox-internal (no host `-p` flag).

### 2.2 Legacy / standalone scripts (still present, not the active path)

- `src/consumer/shopper.py` — CLI for consumer mode ("I want to buy a keyboard under RM200"). Imports `core.agent` (dataclasses `Product`, `SearchResult`, `PurchaseResult`, `BudgetPolicy`) plus `discover_products`, `search_with_comparison`, `purchase`, `generate_audit_report`. Talks to `http://$ACP_HOST:$ACP_PORT` (single-merchant default `127.0.0.1:8081`).
- `src/enterprise/procurement.py` — CLI for enterprise / bulk mode ("50 keyboards"). Same imports, parses quantity/budget/deadline, emits supplier-comparison table.
- `src/merchant/acp_server.py` — Original single-merchant ACP server kept as reference; not used by the two-sandbox flow.
- `src/core/agent.py` — Shared logic (HTTP discovery, search, comparison with external prices, budget enforcement, audit markdown). Defines `CONSUMER_POLICY` (RM500/txn, RM1000/day, auto-approve < RM200) and `ENTERPRISE_POLICY` (RM50 000/txn, RM100 000/day, auto-approve < RM1000, approval > RM5000, dual > RM20 000).

These legacy files are kept for the CLI / `--interactive` modes and as a reference. The active demo flow uses the LLM-driven bridges above.

---

## 3. Stripe integration

Per-merchant, test-mode only.

| Item | Where it lives |
|---|---|
| Test secret keys | `.env` (project root) — `STRIPE_SECRET_KEY_BOB`, `STRIPE_SECRET_KEY_ALICE`. Mirrored to the merchant sandbox `/sandbox/project/.env`. |
| Per-server selection | `acp_server.py` reads `STRIPE_SECRET_KEY_${MERCHANT_ID_UPPER}` first, falling back to `STRIPE_SECRET_KEY`. |
| Key guard | Script refuses to start unless the key starts with `sk_test_`. |
| Sandbox egress policy | `config/nemoclaw-policy-merchant.yaml` → `network_policies.stripe` allows `api.stripe.com:443` only for the `python3` binaries. |
| Consumer sandbox policy | `config/nemoclaw-policy-consumer.yaml` → `network.allowed` lists `api.stripe.com` and `mcp.stripe.com` for documentation, but **the buyer code never calls Stripe** (enforced by SKILL.md + the absence of `stripe.api_key` in buyer scripts). |
| Modes | Auto-pay: `stripe.PaymentIntent.create` + `stripe.PaymentIntent.confirm(payment_method="pm_card_visa")` → instant order. Standard: `stripe.checkout.Session.create` returning a hosted `checkout_url`. |

Two flows from the same endpoint:

- **`POST /acp/checkout_sessions` with `auto_pay: true`** → server creates `PaymentIntent`, immediately confirms with `pm_card_visa`, checks `intent.status == "succeeded"`, writes both `checkout_sessions` and `orders` rows, returns `status: completed` with `order_id` + `stripe_payment_intent_id`. No browser, no webhook.
- **`POST /acp/checkout_sessions` without `auto_pay`** → server creates a `stripe.checkout.Session`, stores `status: ready_for_payment`, returns `checkout_url`. Buyer either opens the URL or polls `GET /acp/checkout_sessions/{id}/status`, which calls `stripe.checkout.Session.retrieve` and materialises the order when Stripe reports `complete`.

Per-merchant SQLite databases at `data/acp_orders_<merchant_id>.db` with two tables (`checkout_sessions`, `orders`). `orders.payment` JSON contains `stripe_payment_intent_id` for traceability.

---

## 4. NemoClaw + OpenShell integration

There are two OpenShell / NemoClaw primitives in play:

### 4.1 Network policy (NemoClaw sandbox enforcement)

`config/nemoclaw-policy-*.yaml` files are loaded into each sandbox at creation. They whitelist outbound endpoints per binary path and per host:port.

| Sandbox | Policy | Allowed endpoints |
|---|---|---|
| Merchant | `nemoclaw-policy-merchant.yaml` | `api.stripe.com:443` (Stripe), `host.docker.internal:8090` (registry), `inference.local:443` (LLM), `nousresearch.com` / `hermes-agent.nousresearch.com` |
| Consumer | `nemoclaw-policy-consumer.yaml` | `127.0.0.1:8081`, `api.stripe.com`, `mcp.stripe.com`, `api.openai.com`, `integrate.api.nvidia.com`. Documents Stripe allow-list — buyer code does not call Stripe. |
| Enterprise | `nemoclaw-policy-enterprise.yaml` | Adds `*.acp-merchants.com`, `*.acp-bulk-suppliers.com`; wider limits and dual-approval above RM20 000 |
| ACP merchant preset | `nemoclaw-policy-acp.yaml` + `policy-buyer-extra.yaml` + `policy-merchant-stripe.yaml` | Per-host allow-lists for `host.openshell.internal` and `host.docker.internal`; CIDR-restricted to RFC1918 + ULA. |
| Stripe Link CLI | `nemoclaw-policy-stripe-link.yaml` | `login.link.com`, `app.link.com`, `api.link.com`, `link.com` |

Plus filesystem/process policy: `landlock: best_effort`, `run_as_user: sandbox`, read-only `/usr /lib /opt/hermes /etc`, read-write `/sandbox /tmp /proc /sandbox/data`.

### 4.2 OpenShell L7 proxy (LLM inference)

The LLM proxy is exposed at `http://10.200.0.1:3128` (HTTP CONNECT proxy with self-signed cert) and only reachable **from inside the buyer sandbox**. The endpoint behind it is `https://inference.local/v1` (OpenAI-compatible).

Both `buyer_agent_bridge.py` and `merchant_agent_bridge.py` call it the same way:

```python
PROXY_URL = "http://10.200.0.1:3128"
ctx = ssl._create_unverified_context()  # self-signed cert
opener = urllib.request.build_opener(
    ProxyHandler({"https": PROXY_URL, "http": PROXY_URL}),
    HTTPSHandler(context=ctx),
)
# POST https://inference.local/v1/chat/completions
# Model: NEMOCLAW_MODEL = stepfun/step-3.7-flash:free
# Auth: NEMOCLAW_PROVIDER_KEY (header "Bearer ...")
```

Important: the merchant sandbox does **not** see the OpenShell proxy (`10.200.0.1:3128` unreachable from there — confirmed in `handoff.md`). Workaround: every LLM call in `merchant_agent_bridge.py` is actually an in-sandbox HTTP call to the local merchant agent web server, which itself fans out… in practice the merchant's `--serve` mode embeds the same proxy call, but if the network is wrong the call is re-routed back through the buyer sandbox. The buyer bridge, by contrast, talks to the proxy directly.

### 4.3 Sandbox networking

Both containers are on the `openshell-docker` bridge:
- Buyer sandbox = `nous-hackathon-hermes` (`172.18.0.2`)
- Merchant sandbox = `nous-hackathon-merchant` (`172.18.0.3`)

Merchant servers bind only to `0.0.0.0` inside the sandbox (or `host.docker.internal` for the registry), so `0.0.0.0:8081` on the **Windows host** is empty. Only `:8095` and `:8096` are host-published. `host.docker.internal` and `host.openshell.internal` are the names a sandbox uses to reach host-published ports (used by the registry in single-host legacy mode).

The buyer sandbox reaches the merchant sandbox directly by IP (`REGISTRY_HOST=172.18.0.3` is the default in `buyer_agent_bridge.py` and every shopper script). No host relay.

---

## 5. Sequence diagrams

### 5.1 Happy path — auto-pay (the demo)

```
1. User types "Buy 2 gel pen sets from Alice" in browser.
   |
   v
2. POST http://127.0.0.1:8095/api/chat
   BuyerDashboard (host:8095) writes {query,mode,confirmed:false} to
       .tmp/buyer_request_<id>.json
   docker cp into buyer sandbox at /tmp/buyer_request_<id>.json
   |
   v
3. docker exec ... python3 buyer_agent_bridge.py /tmp/buyer_request_<id>.json
   Inside buyer sandbox:
     3a. Buyer bridge POSTs https://inference.local/v1/chat/completions
         (via OpenShell proxy 10.200.0.1:3128) with the SYSTEM_PROMPT
         and the TOOL_SCHEMA:
           - discover_merchants, list_merchant_catalog, search_products,
             check_policy, buy, get_audit
     3b. LLM picks tools. First call: discover_merchants
            -> subprocess: discover_merchants.py
                 -> HTTP GET  http://172.18.0.3:8090/merchants       (registry)
                 -> HTTP GET  http://172.18.0.3:8082/.well-known/acp.json
                 -> HTTP GET  http://172.18.0.3:8081/.well-known/acp.json
     3c. LLM calls search_products("pen")
            -> subprocess: compare_products.py
                 -> GET 172.18.0.3:8090/merchants
                 -> GET 172.18.0.3:8082/acp/feed/products?q=pen
                 -> GET 172.18.0.3:8081/acp/feed/products?q=pen
                 (rank by cheapest variant, honour SSRF allow-list)
     3d. LLM calls check_policy(mode=consumer, amount_myr_cents=5000)
            -> subprocess: check_policy.py (pure local; mirror of NemoClaw policy)
     3e. LLM presents offer; asks user to confirm.
   Bridge writes JSON response to /tmp/buyer_response_<id>.json
   docker cp back to .tmp/ on host. BuyerDashboard returns it to browser.
   |
   v
4. User clicks "Confirm" -> POST /api/confirm
   BuyerDashboard calls execute_bridge(query, confirmed=True).
   Bridge re-runs the same loop with a system note telling the LLM
   the user has already confirmed. This time the LLM calls `buy`:
            -> subprocess: buy_product.py
                 --product-id prod_pen_set --variant-id sku_pen_set_12
                 --quantity 2 --merchant alices-office-supplies --auto-pay
                 (1) GET 172.18.0.3:8090/merchants        (resolve acp_url)
                 (2) POST http://172.18.0.3:8082/acp/checkout_sessions
                     body: {currency:"MYR", line_items:[...], auto_pay:true}
   |
   v
5. Alice's acp_server.py :8082
     - validates line items against products.json
     - calls stripe.PaymentIntent.create(amount=5000, currency="myr", ...)
     - calls stripe.PaymentIntent.confirm(intent.id, payment_method="pm_card_visa")
     - on status=="succeeded":
         INSERT into checkout_sessions + orders in data/acp_orders_alices-...db
     - returns session JSON {status:"completed", order_id:"ord_...",
                              stripe_payment_intent_id:"pi_...", ...}
   |
   v
6. buy_product.py returns the order to the LLM agent. LLM calls get_audit:
            -> subprocess: get_audit.py --order-id ord_... --merchant alices-...
                          --mode consumer --query "pen set"
                 (1) GET http://172.18.0.3:8082/acp/orders/ord_...
                 (2) write markdown to /tmp/audit_<ts>.md
   |
   v
7. Bridge writes final JSON (with audit_preview, order_id, stripe_pi) to
   /tmp/buyer_response_<id>.json. BuyerDashboard records it in ORDER_HISTORY,
   surfaces it to the browser, and stores the audit markdown for /api/audit/<id>.
```

### 5.2 Browser -> merchant dashboard (for completeness)

```
Browser  ->  GET  http://127.0.0.1:8095/api/orders
BuyerDashboard.fetch_all_orders():
   for each merchant:
     docker exec merchant-sbx curl http://172.18.0.3:<port>/api/orders
       -> acp_server.py: read SQLite orders table
       -> return JSON
   aggregate, sort by created_at desc, return.
```

```
Browser  ->  GET  http://127.0.0.1:8096/dashboard  (combined merchant dashboard)
combined_merchant_dashboard.py  -> direct HTTP to 172.18.0.3:8081 and :8082
                                  for catalog + orders.
```

### 5.3 Shop owner mutating inventory (merchant LLM loop)

```
Browser  ->  POST http://127.0.0.1:8083/api/chat    (or :8084 for Alice)
merchant_agent_bridge.py (--serve, in merchant sandbox)
   SYSTEM_PROMPT describes shop-owner capabilities.
   TOOL_SCHEMA: list_products, get_product, sales_summary,
                top_products, recent_orders,
                update_product_price, set_availability, update_product_text.
   Loop:
     LLM POSTs to OpenShell proxy (note: merchant sandbox cannot reach the
     proxy directly per handoff.md; in practice this LLM call is handled
     either by local proxy if present or by routes baked into the bridge).
     On tool call:
       - get_product / list_products:
            urllib GET http://127.0.0.1:<port>/acp/feed/products[/{id}]
       - sales_summary / top_products / recent_orders:
            urllib GET http://127.0.0.1:<port>/api/inventory/{summary,top_products,recent_orders}
       - update_product_price / set_availability / update_product_text:
            urllib POST http://127.0.0.1:<port>/api/inventory/update
              body validated (prod_/sku_ regex, price bounds)
              acp_server.py writes products.json atomically and bumps mtime
              next feed request picks up the change (hot reload)
   LLM is forced to present the diff and ask for explicit confirmation
   before mutating (mirroring shopper rule).
```

---

## 6. NemoClaw policy / spend gates

`check_policy.py` is the buyer-side gate (in-script). `config/nemoclaw-policy-*.yaml` is the sandbox-enforced gate. Both share identical numbers so either layer alone is sufficient.

| Mode | Max/txn | Daily | Auto-approve | Approval | Dual approval |
|---|---|---|---|---|---|
| Consumer | RM500 | RM1 000 | < RM200 | ≥ RM200 | — |
| Enterprise | RM50 000 | RM100 000 | < RM1 000 | > RM5 000 | > RM20 000 |

`creditentials:` block in the YAMLs declares `stripe_api_key` (always injected at runtime, never stored on disk) and per-mode cost-center / merchant URL. `payment_rails.stripe` is the only enabled rail — Alipay / WeChat Pay / UnionPay are explicitly blocked.

`audit:` in policy YAMLs dictates retention (30 d consumer, 365 d enterprise with `approval_chain, cost_center, compliance_metadata, supplier_verification`). Audit markdown is emitted by `get_audit.py` to `docs/audits/` or `AUDIT_OUTPUT_DIR` and is what `/api/audit/<order_id>` returns to the browser.

---

## 7. Endpoints catalogue

Registry (`src/registry/main.py`, port 8090):
- `GET /merchants`, `GET /merchants/<id>`, `POST /merchants`, `GET /health`.

Merchant ACP (`src/hermes-skills/merchant/scripts/acp_server.py`):
- `GET /.well-known/acp.json` — discovery doc (ACP version, capabilities, payment handlers).
- `GET /acp/feed/products[?q=&category=]`, `GET /acp/feed/products/{id}` — product feed (hot-reloaded from `products.json`).
- `POST /acp/checkout_sessions` — `{currency, line_items, fulfillment_details, auto_pay?}`. Auto-pay path confirms with `pm_card_visa` and returns `completed` synchronously; standard path returns `ready_for_payment` + Stripe-hosted URL.
- `GET /acp/checkout_sessions/{id}` — stored session row.
- `GET /acp/checkout_sessions/{id}/status` — calls `stripe.checkout.Session.retrieve` and materialises the order if Stripe reports `complete`.
- `POST /acp/checkout_sessions/{id}/complete` — manual completion.
- `POST /acp/checkout_sessions/{id}/cancel` — expires the Stripe session.
- `GET /acp/orders`, `GET /acp/orders/{id}` — order history.
- `GET /api/orders` — orders + sessions for the dashboard.
- `GET /api/inventory/summary|top_products|recent_orders` — analytics.
- `POST /api/inventory/update` — atomic price/availability/text mutation (validated).
- `GET /dashboard`, `GET /health`.

Buyer dashboard (`src/hermes-skills/shopper/scripts/buyer_dashboard.py`, port 8095):
- `GET /`, `/dashboard` — HTML (Stripe account IDs injected for dashboard links).
- `GET /assets/<name>` — logo and other assets (path-traversal protected).
- `POST /api/chat` — runs buyer_agent_bridge once with `confirmed:false`.
- `POST /api/intent` — natural-language cart (editable line items).
- `POST /api/confirm` — cart checkout; requires prior **payment card** authorization (`auto_pay` only).
- `GET/POST /api/payment_authorization_status`, `begin_payment_authorization`, `finish_payment_authorization`, `unlink_payment_card` — sidebar one-time Stripe setup.
- `GET /api/status`, `/api/merchants`, `/api/orders`, `/api/order/<id>`, `/api/order/<id>/audit`.
- **Audit resolution:** `GET {BOB_URL}/acp/audit/<id>` first; synthesize from order JSON if needed. Slow buyer-sandbox file scan only when `AUDIT_USE_SANDBOX=1`.
- **Ops:** restart buyer with `scripts/restart_buyer_dashboard.sh` (git-bash). Do not invoke `restart_buyer_dashboard.ps1` via `powershell.exe` from Hermes MSYS (session hang).

Merchant agent web UI (`merchant_agent_bridge.py --serve`, ports 8083/8084):
- `GET /` — embedded HTML chat.
- `POST /api/chat` — runs the merchant agent loop (catalog/analytics/update).

---

## 8. Who talks to whom — at a glance

| Caller | Callee | Mechanism | Purpose |
|---|---|---|---|
| Browser | BuyerDashboard :8095 | HTTPS | Chat, confirm, audit, orders |
| BuyerDashboard | Buyer sandbox | `docker cp` + `docker exec` via WSL | File-bridge request/response |
| Buyer sandbox | OpenShell proxy 10.200.0.1:3128 → `inference.local` | HTTPS (CONNECT proxy, self-signed) | LLM chat completions |
| Buyer bridge subprocesses | Merchant sandbox :8090 | HTTP | Registry lookup |
| Buyer bridge subprocesses | Merchant sandbox :8081/:8082 | HTTP | Feed, discovery, checkout, orders |
| Merchant sandbox | `api.stripe.com:443` | HTTPS (Stripe SDK) | PaymentIntent / Checkout Session |
| Merchant server | `data/acp_orders_<merchant>.db` | SQLite | Session + order storage |
| Merchant server | `products.json` | disk read, mtime watch | Hot-reload catalog |
| Browser | Combined merchant dashboard :8096 | HTTPS | Both merchants in one UI |
| Combined merchant dashboard | Merchant sandbox :8081/:8082 | HTTP | Catalog + orders |
| Merchant agent :8083/:8084 | Same merchant's :8081/:8082 (loopback) | HTTP | Shop tools |
| Audit markdown | ACP `GET /acp/audit/{order_id}` + optional buyer sandbox `/tmp/audit_*.md` if `AUDIT_USE_SANDBOX=1` | HTTP / disk | Order modal + `/api/order/<id>/audit` |

There are **no** external queues, brokers, or event buses. Inter-sandbox state coordination is by (a) direct HTTP, (b) Stripe callbacks, or (c) the dashboard's file bridge into Docker.

---

## 9. Failure / hardening notes already in the code

- Sentinel audit 2026-06-21 (`buyer_agent_bridge.py`) — SSRF allow-list on `acp_url` host/port (`ALLOWED_MERCHANT_HOSTS = {172.18.0.3, 127.0.0.1, host.docker.internal, inference.local, 10.200.0.1}`; `ALLOWED_MERCHANT_PORTS = {8090, 8081, 8082, 3128}`). Registry-served URLs cannot pivot to internal services.
- `acp_server.py` input validation — `MAX_QUANTITY = 10_000`, `MIN_AMOUNT_CENTS = 1`, `MAX_AMOUNT_CENTS = 100_000_00` (RM 100 000 cap), Stripe-key format check, missing-arg checks in `buy_product.py`.
- `Idempotency-Key` header on `/api/confirm` (5-minute TTL) prevents double-charges on browser double-click.
- Path-traversal protection on `/assets/<name>` in `buyer_dashboard.py` (resolve-based containment).
- `dashboard / assets` routes all use Pathlib, not string concatenation.
- Hot-reload of `products.json` so merchant LLM price changes take effect without restarting.

Known gaps (per README + handoff):
- No ACP auth on any endpoint.
- No Stripe webhook handler — relies on polling (`/status`) or synchronous auto-pay.
- Sandbox IPs are hard-coded (`172.18.0.2` / `172.18.0.3`); would need Docker DNS for production.
- Merchant LLM traffic depends on OpenShell proxy reachability; handoff documents this was unstable in the merchant sandbox at one point.

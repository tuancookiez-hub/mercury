# NEMOHERMES ACP Exchange — Design Concept (Technical Deep Dive)

> **How to use this file:** Paste **IMAGE PROMPT** blocks into ChatGPT to generate architecture posters, C4-style diagrams, sequence charts, or security boundary illustrations. This version is **engineering-accurate** for the NousHackathon / NemoClaw ACP Exchange codebase.

---

## System identity

| Item | Value |
|------|--------|
| Repo | `NousHackathon` |
| Product | NemoClaw ACP Exchange (NEMOHERMES dashboards) |
| Protocol | ACP (Agent Commerce Protocol) checkout sessions + orders |
| Agent framework | **Hermes Agent** skills (`shopper`, `merchant`) |
| Isolation runtime | **NemoClaw / OpenShell** Docker sandboxes, policy YAML |
| Payments | Stripe (per-merchant test keys, `PaymentIntent` auto-pay or Checkout Session) |
| LLM | OpenAI-compatible `https://inference.local/v1` via OpenShell L7 proxy `10.200.0.1:3128` (buyer sandbox) |

---

## What the system solves (technical framing)

| Problem | Approach in this project |
|---------|---------------------------|
| Untrusted agent code touching payment credentials | Stripe SDK only in **merchant** `acp_server.py`; buyer scripts use HTTP ACP only |
| Ad-hoc integrations per store | **ACP** HTTP API + **registry** discovery (`GET /merchants`) |
| Unbounded agent spend | `BudgetPolicy` + `check_policy` tool + user `confirmed` flag before `buy` |
| Opaque agent actions | Tool scripts return JSON; `get_audit` writes markdown reports; SQLite orders |
| LLM hallucinating purchases | Function-calling loop with deterministic tools (`buy_product.py`, etc.) |
| Cross-tenant merchant isolation | Separate `MERCHANT_ID`, port, `STRIPE_SECRET_KEY_*`, SQLite DB per merchant |

---

## Frontend vs backend (clear split)

### Frontend (host — what humans hit)

| Component | Path | Port | Stack |
|-----------|------|------|--------|
| Buyer dashboard | `src/hermes-skills/shopper/scripts/buyer_dashboard.py` | **8095** | Embedded HTML/CSS/JS in Python `http.server`; chat UI, KPIs, route status |
| Combined merchant dashboard | `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py` | **8096** | Same pattern; shop selector Bob / Alice |
| Static assets | `/assets/logo.png` | via 8095/8096 | Served from dashboard script folders |

**Frontend does not** run LLM or Stripe. It **relays** to sandboxes via `wsl.exe` → `docker exec` and file-based request/response bridges.

### Backend — buyer sandbox (`172.18.0.2`)

| Component | Role |
|-----------|------|
| `buyer_agent_bridge.py` | LLM agent loop, `TOOL_SCHEMA`, reads `confirmed` from request JSON |
| Tool scripts | `discover_merchants.py`, `search_products.py`, `compare_products.py`, `check_policy.py`, `buy_product.py`, `confirm_order.py`, `get_audit.py` |
| Invocation | Spawned per request (no always-on HTTP port in buyer sandbox) |

### Backend — merchant sandbox (`172.18.0.3`)

| Component | Port | Role |
|-----------|------|------|
| `registry/main.py` | 8090 | In-memory merchant directory, seeds Bob + Alice ACP URLs |
| `acp_server.py` (Bob) | 8081 | ACP + Stripe + SQLite + hot-reload `products.json` |
| `acp_server.py` (Alice) | 8082 | Same, second tenant |
| `merchant_agent_bridge.py --serve` | 8083 / 8084 | Shop-owner LLM tools → inventory/analytics HTTP on same merchant ACP |

### Backend — legacy (host CLI, optional)

| Component | Role |
|-----------|------|
| `src/core/agent.py` | Shared ACP HTTP client, policies, audit helpers |
| `src/consumer/shopper.py`, `src/enterprise/procurement.py` | CLI entrypoints |
| `src/merchant/acp_server.py` | Older single-merchant server (reference) |

---

## Data layer

| Store | Location | Contents |
|-------|----------|----------|
| Catalog | `src/hermes-skills/merchants/{id}/products.json` | SKUs, prices; mtime hot-reload in `get_catalog()` |
| Orders | `data/acp_orders_{merchant_id}.db` | `checkout_sessions`, `orders` tables |
| Registry | RAM in `registry/main.py` | Merchant metadata (not persisted) |
| Bridge temp | `.tmp/`, `/tmp` in containers | `buyer_request_*.json`, `buyer_response_*.json`, `audit_*.md` |
| Policies | `config/nemoclaw-policy-*.yaml` | Egress allowlists for consumer/merchant/enterprise |

---

## End-to-end purchase sequence (technical)

```mermaid
sequenceDiagram
  participant Browser
  participant BD as buyer_dashboard :8095
  participant Docker as docker exec / file bridge
  participant BAB as buyer_agent_bridge
  participant LLM as inference.local via :3128
  participant Tools as shopper scripts
  participant Reg as registry :8090
  participant ACP as acp_server :8081/8082
  participant Stripe as api.stripe.com

  Browser->>BD: POST /api/chat {query}
  BD->>Docker: write req.json, exec bridge
  Docker->>BAB: python buyer_agent_bridge.py
  loop tool calls
    BAB->>LLM: chat/completions + tools
    LLM->>Tools: discover / compare / check_policy
    Tools->>Reg: GET /merchants
    Tools->>ACP: GET catalog / search endpoints
  end
  BAB-->>Browser: offer needs confirm
  Browser->>BD: POST /api/chat {query, confirmed:true}
  BAB->>LLM: buy tool
  LLM->>Tools: buy_product.py
  Tools->>ACP: POST /acp/checkout_sessions auto_pay
  ACP->>Stripe: PaymentIntent create + confirm pm_card_visa
  ACP-->>Tools: session completed
  Tools->>ACP: GET /acp/orders/{id}
  Tools-->>BAB: audit path
  BAB-->>BD: response JSON
  BD-->>Browser: chat + order metadata
```

---

## Container topology (ASCII for image models)

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ WINDOWS HOST                                                            │
│  buyer_dashboard.py          combined_merchant_dashboard.py             │
│       :8095                           :8096                             │
│         │ docker exec / file bridge      │ docker exec + HTTP to        │
│         ▼                                ▼ 172.18.0.3                   │
│  ┌──────────────────────┐         ┌──────────────────────────────────┐  │
│  │ BUYER SANDBOX        │  HTTP   │ MERCHANT SANDBOX 172.18.0.3      │  │
│  │ 172.18.0.2           ├────────►│ registry :8090                   │  │
│  │ buyer_agent_bridge   │         │ acp_server Bob :8081 ──► Stripe  │  │
│  │ + tool scripts       │         │ acp_server Alice :8082 ─► Stripe │  │
│  │ LLM ──► :3128 proxy  │         │ merchant_agent :8083/8084        │  │
│  └──────────────────────┘         └──────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## Hermes skills map

```text
src/hermes-skills/
├── shopper/SKILL.md          # Buyer persona rules (no Stripe, confirm before buy)
├── shopper/scripts/          # Bridge + tools + buyer_dashboard
├── merchant/SKILL.md         # Merchant rules (payment before fulfill, confirm mutations)
├── merchant/scripts/         # acp_server, merchant_agent_bridge, combined dashboard
└── merchants/*/products.json # Tenant catalogs
```

**Hermes** = skill definitions + agent behavior expectations.  
**NemoClaw** = where those scripts execute under policy.

---

## Security boundaries (why NemoClaw + Hermes = safe)

| Layer | Mechanism |
|-------|-----------|
| **Credential isolation** | `STRIPE_SECRET_KEY_BOB` / `_ALICE` loaded only in merchant `acp_server.py` |
| **Network isolation** | ACP ports bound on sandbox IP; not published to host except 8095/8096 UI |
| **Egress allowlists** | `config/nemoclaw-policy-merchant-stripe.yaml` etc. — merchant Python → Stripe:443; buyer → inference + RFC1918 ACP |
| **Inference path** | `inference.local` reachable from buyer sandbox via `10.200.0.1:3128`; not from host |
| **Skill-enforced logic** | SKILL.md hard rules + tool-only side effects (subprocess scripts, not ad-hoc shell) |
| **Human-in-the-loop** | `confirmed: true` injected into bridge system prompt before `buy` |
| **Payment test mode guard** | Code expects `sk_test_` for demo keys |
| **Auditability** | SQLite order rows + `audit_*.md` from `get_audit.py` |

**Narrative for diagrams:** Draw **trust zones**: Zone A = Buyer sandbox (untrusted agent, no secrets). Zone B = Merchant sandbox (trusted with Stripe). Zone C = Host UI (thin relay). Arrows crossing zones are **only** HTTP ACP and docker-mediated files — never env vars with Stripe keys.

---

## API surface (merchant ACP server — condensed)

| Method | Path | Caller |
|--------|------|--------|
| GET | `/health` | Ops |
| GET | `/acp/products` or catalog routes | Buyer tools |
| POST | `/acp/checkout_sessions` | `buy_product.py` |
| GET | `/acp/checkout_sessions/{id}` | Status polling |
| GET | `/acp/orders/{id}` | `get_audit.py` |
| GET | `/api/inventory/summary`, `top_products`, `recent_orders` | Dashboards / merchant LLM |
| POST | `/api/inventory/update`, `add` | Merchant LLM (user-confirmed) |

Registry: `GET /merchants`, `GET /merchants/{id}`, `POST /merchants`, `GET /health`.

---

## Gaps & technical debt (for roadmap diagram)

1. **Registry persistence** — re-seed on restart; no TLS/auth on internal HTTP.  
2. **Static IPs** `172.18.0.2` / `.3` hardcoded in buyer tools.  
3. **Merchant LLM** inference proxied through buyer sandbox (handoff documented workaround).  
4. **Container name hashes** hardcoded in merchant dashboard — fragile on recreate.  
5. **Dual ACP implementations** — legacy `src/merchant/acp_server.py` vs parameterized hermes-skills version.  
6. **UI ↔ API** — Accept Offer button not wired; KPIs partially static.  
7. **No `.env.example`** — onboarding friction for new merchants.  
8. **Federated registry / merchant signup** — not implemented (future).

---

## Future architecture (when merchants expose ACP at scale)

```mermaid
flowchart TB
  subgraph Buyers["Buyer fleet"]
    H1[Hermes consumer]
    H2[Hermes enterprise procurement]
  end

  subgraph Trust["NemoClaw trust plane"]
    SB1[Buyer sandboxes]
    SB2[Merchant sandboxes per tenant]
  end

  subgraph Discovery["Discovery layer"]
    REG[Federated ACP Registry]
    OID[Merchant onboarding + KYC hook]
  end

  subgraph Merchants["Merchant plane"]
    M1[ACP endpoint + catalog]
    M2[Stripe Connect or per-merchant keys]
  end

  H1 --> SB1
  H2 --> SB1
  SB1 -->|ACP HTTPS| REG
  REG --> M1
  OID --> M1
  M2 --> SB2
  SB2 --> M1
```

**Scale thesis:** Registry becomes a **multi-tenant index** (category, geography, trust score, ACP version). Each merchant runs **their own NemoClaw merchant sandbox** (or hosted equivalent) exposing ACP. Buyers only need a **Hermes shopper skill** + policy profile. **Stripe Connect** could replace per-merchant test keys for production.

---

## Visual style (technical diagrams)

Same as summary doc: background `#08111F`, borders `#243D63`, accent `#76B900`, text `#EAF1FF`.  
Prefer **labeled boxes with port numbers**, **dashed lines for docker exec**, **solid for HTTP ACP**, **lock icons on sandbox perimeters**.

---

## IMAGE PROMPT T1 — C4 Container diagram (16:9)

```text
Technical architecture poster, dark navy #08111F, engineering diagram style.

Containers:
- "Host: buyer_dashboard :8095" and "Host: merchant_dashboard :8096" at top, labeled Python http.server + embedded SPA.
- Docker boundary "OpenShell network openshell-docker".
- Inside left container IP 172.18.0.2 "Buyer NemoClaw sandbox": buyer_agent_bridge, subprocess tools, arrow to "L7 proxy 10.200.0.1:3128" then "inference.local LLM".
- Inside right container IP 172.18.0.3 "Merchant NemoClaw sandbox": boxes registry:8090, acp_server:8081, acp_server:8082, merchant_agent:8083/8084.
- External service "Stripe API" with dashed line ONLY from acp_server boxes.
- Data stores: SQLite cylinders "acp_orders_*.db", file icons "products.json".

Legend: solid arrow = HTTP ACP; dotted = docker exec file bridge; red lock = no Stripe in buyer sandbox.

Title: "NEMOHERMES — NemoClaw + Hermes ACP Exchange (Container View)"
Font: monospace port labels, serif HERMES wordmark.
```

---

## IMAGE PROMPT T2 — Security trust zones (16:9)

```text
Three-zone security diagram on dark background.

Zone 1 (left, green border): "Untrusted Buyer Agent Zone — NemoClaw 172.18.0.2"
  Lists: Hermes shopper LLM, discover, compare, check_policy, buy via ACP only.
  Forbidden list with X: STRIPE_SECRET_KEY, api.stripe.com

Zone 2 (center, narrow): "Host Relay Zone"
  Only: buyer_dashboard :8095, merchant_dashboard :8096, docker exec, no payment keys

Zone 3 (right, amber border): "Privileged Merchant Zone — NemoClaw 172.18.0.3"
  Lists: acp_server, Stripe SDK, SQLite, products.json hot-reload
  Allowed egress: api.stripe.com:443

Annotations: "Hermes SKILL.md policy" and "nemoclaw-policy-*.yaml egress" as shield icons.

Title: "Defense in Depth: Why payment keys never reach the buyer sandbox"
```

---

## IMAGE PROMPT T3 — Frontend / backend split (9:16)

```text
Vertical split infographic.

TOP HALF — "Frontend (Human-facing)"
- Browser mockup dark UI, ports 8095 and 8096, labels Chat, KPIs, Order book placeholder.
- Note: "No LLM, no Stripe in browser layer"

BOTTOM HALF — "Backend (Sandboxes)"
- Two stacked server racks as glass containers with exact filenames: buyer_agent_bridge.py, acp_server.py, registry/main.py
- Show data flow arrows between halves labeled POST /api/chat, docker exec, POST /acp/checkout_sessions

Footer: "Hermes skills = backend behavior spec | NemoClaw = backend runtime"

Colors #08111F #76B900 #EAF1FF #243D63
```

---

## IMAGE PROMPT T4 — Scale / merchant onboarding (16:9)

```text
Technical roadmap diagram with two timelines.

Phase 1 (Now): 2 merchants, in-memory registry, local Docker IPs, test Stripe keys.

Phase 2: Persistent registry API, merchant self-serve signup, dynamic ACP URL registration, health checks.

Phase 3: Federated registries, Stripe Connect, enterprise Hermes procurement policies, hosted NemoClaw merchant cells per shop.

Center diagram: API gateway "Register Merchant" POST body fields merchant_id, acp_url, categories, acp_version.

Many buyer agent icons querying one registry then fan-out HTTP to merchant ACP endpoints.

Title: "From demo to marketplace: merchants expose ACP, buyers discover via Hermes"
```

---

## IMAGE PROMPT T5 — Component dependency graph

```text
Dark engineering graph diagram. Nodes as rounded rectangles with file paths:

buyer_dashboard.py → buyer_agent_bridge.py → {discover_merchants, buy_product, get_audit,...}
buy_product.py → registry:8090, acp_server:8081/8082
acp_server.py → stripe SDK, products.json, SQLite
combined_merchant_dashboard.py → merchant_agent_bridge.py → acp_server inventory APIs
consumer/shopper.py → core/agent.py → legacy acp (dashed gray = deprecated path)

Use dashed gray for legacy path, solid green for production sandbox path.

Title: "NousHackathon src/ dependency graph (production vs legacy)"
```

---

## Key env vars (names only — for labels on diagrams)

`STRIPE_SECRET_KEY_BOB`, `STRIPE_SECRET_KEY_ALICE`, `REGISTRY_HOST`, `REGISTRY_PORT`, `MERCHANT_HOST`, `MERCHANT_ID`, `MERCHANT_PORT`, `ACP_HOST`, `ACP_PORT`, `NEMOCLAW_INFERENCE_BASE_URL`, `NEMOCLAW_MODEL`, `BUYER_DASHBOARD_PORT`, `MERCHANT_DASHBOARD_PORT`

---

## Related repo docs

- `docs/ACP_COMMERCE_FLOW.md` — full sequence + endpoint catalogue  
- `handoff.md` — UI state, branding, restart commands  
- `plans/10-two-sandbox-ai-to-ai-commerce.md` — two-sandbox design intent  

---

*Document version: technical — for architecture images & engineering narrative. Pair with `design-concept-summary.md` for non-technical visuals.*
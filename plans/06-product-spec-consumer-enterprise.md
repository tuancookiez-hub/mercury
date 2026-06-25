# Product Spec — Hermes Shopper (Consumer + Enterprise)

Date: 2026-06-19
Status: DRAFT

## Product name

**Hermes Shopper** — AI shopping agent powered by ACP, sandboxed by NemoClaw, paid through Stripe.

## Two modes

### Consumer Mode — "Hey Hermes, buy me a keyboard"

**Target:** Individual user, personal shopping, single items or small bundles.

**UX principle:** Conversational, seamless, asks smart questions.

```text
User: "Hey Hermes, I want to buy a keyboard"

Hermes: "Sure! A few quick questions:
        1. What size? (full, TKL, 60%, 75%)
        2. Switch type? (clicky, tactile, linear)
        3. Budget range?
        4. Wired or wireless?"

User: "TKL, tactile, under RM200, wired"

Hermes: "Searching ACP merchants and Stripe catalog..."

Hermes: "Found 5 options that match. Top 3:

        1. Keychron K8 TKL — RM179 (ACP merchant: TechStore)
           tactile switches, wired, 4.7★
        2. Royal Kludge RK71 — RM149 (ACP merchant: GadgetsMY)
           tactile, wired/Bluetooth, 4.5★
        3. Redragon K552 — RM89 (Stripe catalog)
           tactile, wired, 4.3★

        Best value: Redragon K552 at RM89
        Best quality: Keychron K8 at RM179

        External reference: Shopee has similar at RM75 but
        non-Stripe merchant (NemoClaw blocks non-ACP payment).

        Which one? Or should I just get the best value?"

User: "Get the Keychron"

Hermes: "Creating ACP checkout session...
        Budget check: RM179 < RM200 ✓
        Network check: ACP endpoint allowed ✓
        Payment: Stripe Shared Payment Token

        ✅ Purchased. Receipt below.
        Remaining budget: RM21
        Estimated delivery: 3-5 days
        Audit log saved."
```

**Consumer mode features:**
- Conversational product discovery
- Smart clarifying questions (size, type, budget, preferences)
- Price comparison across ACP merchants + Stripe catalog
- External price reference (Shopee/Lazada for comparison only)
- One-tap purchase after user confirms
- Receipt + audit log generated automatically
- Budget enforcement via NemoClaw

### Enterprise Mode — "Procure 50 keyboards for the office"

**Target:** Business user, bulk procurement, B2B purchasing.

**UX principle:** Structured, audit-heavy, approval-gated, cost-optimized.

```text
User: "We need 50 mechanical keyboards for the new office.
       Budget RM8,000 total. Delivery by July 1."

Hermes: "Enterprise procurement mode activated.

        Requirements confirmed:
        - Item: mechanical keyboards × 50
        - Budget: RM8,000 (RM160/unit max)
        - Delivery deadline: July 1, 2026
        - Approval required for orders > RM5,000

        Searching bulk suppliers via ACP..."

Hermes: "Found 4 bulk options:

        ┌───┬──────────────────┬────────┬─────────┬──────────┬──────────┐
        │ # │ Supplier         │ Unit   │ Total   │ Delivery │ ACP?     │
        ├───┼──────────────────┼────────┼─────────┼──────────┼──────────┤
        │ 1 │ TechStore Bulk   │ RM145  │ RM7,250 │ Jun 28   │ Yes      │
        │ 2 │ GadgetsMY B2B    │ RM139  │ RM6,950 │ Jul 3    │ Yes      │
        │ 3 │ OfficeSupply Co  │ RM155  │ RM7,750 │ Jun 25   │ Yes      │
        │ 4 │ ImportDirect     │ RM120  │ RM6,000 │ Jul 10   │ No       │
        └───┴──────────────────┴────────┴─────────┴──────────┴──────────┘

        Analysis:
        ✅ Option 1: Best ACP-eligible, meets deadline, RM750 under budget
        ⚠️ Option 2: Cheapest ACP, but delivery misses deadline by 2 days
        ✅ Option 3: Fastest delivery, but RM250 over option 1
        ❌ Option 4: Cheapest overall, but no ACP (NemoClaw would block)

        Recommendation: Option 1 (TechStore Bulk)
        - Meets deadline ✓
        - Under budget ✓
        - ACP-eligible ✓
        - Savings vs retail: RM2,750 (RM179 × 50 = RM8,950 retail)

        NemoClaw policy check:
        - Order RM7,250 > RM5,000 → requires approval
        - Network: ACP endpoint allowed ✓
        - Budget: RM7,250 < RM8,000 ✓

        Do you approve this purchase?"

User: "Approved"

Hermes: "Creating ACP checkout session for bulk order...

        ✅ Purchase complete.
        Order ID: ORD-2026-0619-001
        Supplier: TechStore Bulk
        Items: 50 × mechanical keyboards
        Total: RM7,250
        Delivery: June 28, 2026
        Payment: Stripe Shared Payment Token (enterprise)

        Audit report:
        - Budget utilized: RM7,250 / RM8,000 (90.6%)
        - Budget remaining: RM750
        - Savings vs retail: RM2,750
        - Policy violations: 0
        - Approval chain: User → Hermes → NemoClaw → Stripe
        - Full audit log saved to /enterprise/audits/2026-06-19-001.md"
```

**Enterprise mode features:**
- Structured procurement workflow
- Bulk pricing discovery
- Delivery deadline tracking
- Multi-supplier comparison table
- Approval workflow (configurable thresholds)
- Detailed audit trail with compliance reporting
- Budget utilization tracking
- NemoClaw enforces higher approval thresholds
- Savings calculation vs retail

## Architecture differences

### Consumer mode

```text
User → Hermes (conversational) → ACP search → Stripe checkout → receipt
         ↑                            ↑
    simple UX              NemoClaw: budget, network whitelist
```

- Single user budget
- Instant approval (under threshold)
- Casual conversation
- Single items or small bundles
- Receipt = simple summary

### Enterprise mode

```text
User → Hermes (structured) → ACP bulk search → comparison table
         ↓                        ↓                    ↓
    approval gate          NemoClaw: stricter     multi-supplier
         ↓                policy, approval        analysis
    Stripe checkout → enterprise audit report → compliance log
```

- Department/company budget
- Approval workflow (thresholds configurable)
- Structured form + table output
- Bulk quantities
- Receipt = full audit trail with compliance metadata

## NemoClaw policy differences

### Consumer policy

```yaml
mode: consumer
network:
  allowed:
    - "api.stripe.com"
    - "mcp.stripe.com"
    - "*.acp-merchants.com"    # ACP endpoints
  blocked:
    - "*"
spend:
  max_per_transaction: 500      # RM500
  max_daily: 1000               # RM1000
  auto_approve_below: 200       # auto-buy under RM200
  require_approval_above: 200   # ask user above RM200
credentials:
  - stripe_api_key              # injected at runtime
```

### Enterprise policy

```yaml
mode: enterprise
network:
  allowed:
    - "api.stripe.com"
    - "mcp.stripe.com"
    - "*.acp-merchants.com"
    - "*.acp-bulk-suppliers.com"
  blocked:
    - "*"
spend:
  max_per_transaction: 50000    # RM50,000
  max_daily: 100000             # RM100,000
  auto_approve_below: 1000      # auto-buy under RM1,000
  require_approval_above: 5000  # require approval above RM5,000
  require_dual_approval_above: 20000  # two approvals above RM20,000
credentials:
  - stripe_api_key              # injected at runtime
  - enterprise_cost_center      # department code
audit:
  retain_days: 365              # keep enterprise audit logs 1 year
  export_format: markdown+json  # compliance-ready
```

## Demo strategy

### Demo the consumer mode (60 seconds)

```text
[0:00] "Hey Hermes, I want a keyboard under RM200"
[0:05] Hermes asks: size? switch type? budget? wired?
[0:10] User answers
[0:15] Hermes searches ACP merchants, finds 3 options
[0:20] Shows comparison, recommends best value
[0:25] User says "get the Keychron"
[0:30] NemoClaw: budget OK, network OK
[0:35] Stripe ACP checkout completes
[0:40] Receipt + audit log
[0:45] "Done. RM179 spent, RM21 remaining."
```

### Demo the enterprise mode (30 seconds, after consumer)

```text
[0:45] "Now enterprise mode: procure 50 keyboards, budget RM8,000"
[0:50] Hermes finds 4 bulk suppliers, shows comparison table
[0:55] NemoClaw: order > RM5,000 requires approval
[1:00] User approves, Stripe checkout, audit report
[1:05] "RM7,250 spent. RM2,750 saved vs retail. Zero violations."
```

### Total demo: ~75 seconds

This shows both modes, both NemoClaw policies, and both Stripe flows in one video.

## What makes this a winning project

| Factor | How we nail it |
|---|---|
| Theme | Agent earns (savings), spends (Stripe), runs operations (enterprise procurement) |
| NemoClaw | Different policies for consumer vs enterprise — shows real trust architecture |
| Hermes | Conversational UX + structured analysis — shows agent intelligence |
| Stripe | ACP — the newest, most cutting-edge Stripe technology |
| Usefulness | Both modes are genuinely useful post-hackathon |
| Viability | Consumer mode is immediately usable; enterprise mode is a clear B2B product |
| Presentation | Two-mode demo tells a complete story in 75 seconds |

## Technical implementation

### Shared core (both modes)

```text
src/
├── core/
│   ├── acp_client.py        # ACP protocol client (feed, cart, checkout)
│   ├── stripe_client.py     # Stripe API wrapper (products, checkout, payments)
│   ├── nemoclaw_policy.py   # NemoClaw policy config + enforcement
│   ├── search.py            # Product search across ACP + Stripe catalog
│   ├── compare.py           # Price comparison engine
│   └── audit.py             # Audit report generator
├── consumer/
│   ├── conversation.py      # Conversational UX (questions, recommendations)
│   ├── budget.py            # Consumer budget tracking
│   └── checkout.py          # Single-item ACP checkout flow
├── enterprise/
│   ├── procurement.py       # Bulk procurement workflow
│   ├── approval.py          # Multi-level approval gates
│   ├── supplier_analysis.py # Multi-supplier comparison
│   └── compliance.py        # Enterprise audit + compliance reports
└── shared/
    ├── receipt.py           # Receipt generation (consumer + enterprise)
    ├── reference_prices.py  # External price comparison (Shopee/Lazada)
    └── nemoclaw_config.py   # Policy YAML generator per mode
```

### ACP integration

```python
# core/acp_client.py (simplified)

class ACPClient:
    """Client for Stripe's Agentic Commerce Protocol"""

    def discover_products(self, query: str, filters: dict) -> list[Product]:
        """Browse ACP merchant feeds"""
        # GET /acp/feed?query=keyboard&filters=...
        pass

    def create_cart(self, products: list[Product]) -> Cart:
        """Create ACP cart with selected products"""
        pass

    def create_checkout(self, cart: Cart, fulfillment: dict) -> CheckoutSession:
        """Create ACP checkout session"""
        # POST /acp/checkout
        pass

    def process_payment(self, checkout: CheckoutSession, payment_token: str) -> PaymentResult:
        """Process payment via Stripe Shared Payment Token"""
        pass
```

## Open questions

1. **ACP availability** — Is ACP accessible to hackathon participants, or do we need to request access?
2. **ACP test mode** — Can we create our own ACP endpoints in Stripe test mode?
3. **Fallback** — If ACP isn't available in time, fall back to Stripe Products API (still strong, just less cutting-edge)
4. **Enterprise suppliers** — Do we need real ACP bulk suppliers, or can we create mock ones in Stripe test mode?
5. **Deployment** — Does the demo run inside NemoClaw sandbox, or does NemoClaw sandbox the agent while the UI runs outside?

## Next steps

1. **Immediate:** Fix WSL/Docker/Node for NemoClaw installation
2. **Parallel:** Research ACP API access (can we use it in test mode?)
3. **Then:** Set up Stripe test account + create product catalog
4. **Then:** Build consumer mode first (simpler, faster to demo)
5. **Then:** Add enterprise mode (same core, different policy + UX)
6. **Then:** NemoClaw policy configuration for both modes
7. **Then:** Demo video showing both modes
8. **Then:** Submission

# NEMOHERMES ACP Exchange — Design Concept (Summary)

> **How to use this file:** Paste sections labeled **IMAGE PROMPT** into ChatGPT (or any image model) to generate infographics, hero slides, or pitch-deck visuals. This version is **non-technical** — for investors, judges, merchants, and first-time viewers.

---

## Product name & one-liner

| Field | Copy |
|--------|------|
| **Brand** | **NEMO** (green) + **HERMES** (white serif) — *NEMOHERMES* |
| **Product** | NemoClaw ACP Exchange |
| **One-liner** | *AI agents shop for people and sell for merchants — safely, in locked rooms, over an open commerce protocol.* |
| **Tagline (optional)** | *Your Hermes finds the deal. NemoClaw keeps the keys.* |

---

## What problem this solves (plain language)

**Today:** Buying at scale means humans clicking through sites, comparing prices, and trusting every app with payment details. Letting software “shop for you” is scary — one bug could drain a wallet or leak card data.

**NEMOHERMES solves:**

1. **Delegated shopping** — You talk to one assistant; it discovers stores, compares offers, checks your budget rules, and only buys after you say yes.
2. **Delegated selling** — Store owners get an AI that manages catalog, pricing, and orders while **real payments** still run through Stripe on the **merchant side only**.
3. **Agent-to-agent commerce** — Buyer AI and seller AI talk in a standard language (**ACP — Agent Commerce Protocol**), not brittle screen-scraping.
4. **Safety by isolation** — Buyer and seller run in **separate NemoClaw sandboxes** (Hermes skills inside). Payment secrets never enter the buyer room.

---

## The story in five steps (for a flow diagram)

1. **You** open the buyer dashboard (web UI).
2. **Your Hermes shopper** (AI in the buyer sandbox) searches a **merchant registry** — who exposes ACP?
3. Hermes compares products and policies, then asks: **“Accept this offer?”**
4. You confirm → Hermes places an order on the merchant’s **ACP endpoint** → merchant charges via **Stripe (test/live)**.
5. You get an **audit receipt** — what was bought, from whom, for how much, with order IDs.

**Merchant mirror:** Shop owner uses the merchant dashboard → **merchant Hermes** updates inventory, reads sales, answers questions — still inside the merchant sandbox, still no cross-leak of Stripe keys to the buyer.

---

## Who is in the picture (cast card)

| Actor | Role | Visual metaphor |
|--------|------|-----------------|
| **Human buyer** | Approves spend, sets intent | Person at laptop |
| **Hermes Shopper** | Search, compare, buy tools + LLM | Green-accent AI in left “vault” |
| **Human merchant** | Owns catalog & payouts | Person at second screen |
| **Hermes Merchant** | Catalog, analytics, price updates | AI in right “vault” |
| **ACP storefront** | Machine-readable shop API | Storefront icon with API badge |
| **Registry** | Yellow-pages for ACP merchants | Directory / map pin list |
| **Stripe** | Payments (merchant-only) | Card terminal behind store wall |
| **NemoClaw** | Sandboxes + network policy | Two glass vaults on a platform |

---

## Safety story (why it’s safe — summary)

**Because everything meaningful runs inside NemoClaw + Hermes, not on a random script on your laptop:**

- **Two vaults:** Buyer sandbox and merchant sandbox are **separate containers**. Buyer code **cannot** read `STRIPE_SECRET_KEY`.
- **Egress policy:** NemoClaw YAML policies allow only what each side needs (e.g. merchant → `api.stripe.com`; buyer → inference + internal ACP URLs).
- **Human gate:** Purchase tools require **explicit user confirmation** before `buy` runs.
- **Audit trail:** Orders land in SQLite + markdown audit reports for traceability.
- **Minimal exposure:** Only two ports face the human (`8095` buyer UI, `8096` merchant UI); ACP and registry stay **inside** the Docker network.

*Elevator line:* **“Hermes negotiates. NemoClaw enforces the walls. Stripe only hears from the store.”*

---

## Future vision — when merchants sign up at scale

**Today (demo):** Two seeded merchants (Bob’s PC Parts, Alice’s Office Supplies) in a local registry.

**Tomorrow (network effect):**

```text
Merchants onboard → publish ACP URL + catalog → Registry (or federated registries)
        ↓
Buyer Hermes agents discover → compare across N merchants → policy-checked purchase
        ↓
Enterprises run procurement agents with higher limits and multi-supplier audits
```

**Why it becomes a big deal:**

- **Merchants:** One ACP endpoint = reachable by **every** compliant buyer agent (B2B procurement, consumer concierges, comparison bots) without rebuilding integrations per partner.
- **Buyers:** One Hermes skill = **trusted delegation** with budget caps, category rules, and confirm-to-buy.
- **Platforms:** NemoClaw becomes the **trust layer** — credential isolation, egress allowlists, optional OpenShell inference proxy.
- **Ecosystem:** ACP is the **USB port for commerce agents** — standard checkout sessions, order status, fulfillment hooks.

**Visual concept for “scale”:** A central **Registry hub** with dozens of store nodes orbiting; buyer vault on the left with one arrow “discover”; many thin ACP lines to stores; Stripe icons **only** behind merchant vaults.

---

## Gaps (honest, for roadmap slide)

| Gap | Why it matters | Future direction |
|-----|----------------|------------------|
| Registry is in-memory | Restarts lose dynamic signups | Persistent registry + merchant onboarding API |
| Hardcoded sandbox IPs | Fragile deployments | DNS/service discovery inside OpenShell network |
| UI polish (buttons, order book) | Demo feels incomplete | Wire Accept Offer, live KPIs, audit viewer |
| Single inference path | Merchant LLM routed via buyer sandbox | Dedicated proxy policy per sandbox |
| No production merchant self-serve | Manual env + Stripe keys | Merchant signup portal + key vault injection |
| Legacy CLI path parallel to sandbox | Two stories in one repo | Document “demo vs dev” modes clearly |

---

## Visual style guide (use in every image prompt)

| Token | Hex | Use |
|--------|-----|-----|
| Deep background | `#08111F` | Canvas |
| Surface | `#0D1B2E` | Panels |
| Card | `#10233A` | Cards / vaults |
| Border | `#243D63` | Dividers |
| Text primary | `#EAF1FF` | Headlines, HERMES |
| Text dim | `#9FB0C8` | Body |
| NVIDIA green | `#76B900` | NEMO, CTAs, “safe / verified” |
| Green soft | `#9FD356` | Highlights |

**Typography:** “HERMES” in **Times New Roman bold serif** (or similar classical serif). “NEMO” in bold sans, green.  
**Mood:** Dark enterprise dashboard, subtle grid, **no gold gradients**, 3-column layout feel, thin borders, small radius (4–6px).  
**Icon style:** Simple line icons or custom SVG — avoid generic clipart robots.

---

## IMAGE PROMPT A — Hero / pitch slide (16:9)

```text
Create a dark navy infographic (#08111F background) for a product called NEMOHERMES — Agent Commerce Exchange.

Left third: a glass vault labeled "Buyer Sandbox (NemoClaw)" containing a friendly AI assistant icon in NVIDIA green (#76B900), text "Hermes Shopper". A human silhouette approves with a checkmark.

Center: curved arrows showing flow — Discover stores → Compare offers → Confirm → Receipt. Minimal text labels only.

Right third: a second glass vault labeled "Merchant Sandbox (NemoClaw)" with two small storefronts and an AI "Hermes Merchant". Behind the stores, a payment terminal icon labeled "Stripe (merchant only)" — clearly outside the buyer vault.

Between vaults: a small "ACP Protocol" badge and a "Merchant Registry" directory icon.

Top title: "AI-to-AI Commerce, Safely Isolated". Subtitle: "Hermes agents buy and sell. NemoClaw holds the walls."

Style: premium B2B tech, Inter-like sans body, serif word HERMES in #EAF1FF, word NEMO in #76B900. No clutter, no stock photos.
```

---

## IMAGE PROMPT B — User journey (vertical poster)

```text
Vertical infographic, dark theme #08111F, five numbered steps top to bottom with connecting line:

1. User types request on "Buyer Dashboard :8095"
2. Hermes Shopper searches Merchant Registry
3. Side-by-side product cards "Bob" vs "Alice" with price
4. Big green button moment "You confirm purchase"
5. Order complete + Audit receipt

Footer strip: "Payments never enter the buyer sandbox — NemoClaw + Hermes"

Use green #76B900 only for confirmations and brand NEMO. Serif HERMES logo top center.
```

---

## IMAGE PROMPT C — Future scale (ecosystem)

```text
Hub-and-spoke diagram on dark navy background. Center: glowing node "ACP Merchant Registry". Spokes to 12+ small shop icons each tagged "ACP endpoint".

Left isolated capsule "Enterprise & Consumer Buyer Agents (Hermes)" with many thin lines to hub — label "Discover once, buy anywhere policy allows".

Each shop capsule has a tiny lock and Stripe icon only on merchant side.

Title: "When merchants expose ACP, every Hermes buyer can shop them — safely."

Subtitle: "NemoClaw sandboxes scale with the network."

Futuristic but clean, not cyberpunk neon. Colors #08111F, #76B900, #EAF1FF, #243D63 borders.
```

---

## IMAGE PROMPT D — Safety / trust (single slide)

```text
Split-screen trust diagram. Left column titled "What buyer agent CAN do" with green checkmarks: discover, compare, check budget, request confirm, place ACP order.

Right column titled "What buyer agent CANNOT do" with red X: hold Stripe secret keys, call api.stripe.com directly, mutate merchant inventory.

Bottom banner: "NemoClaw egress policy + separate sandboxes = keys stay in merchant vault."

Brand NEMOHERMES bottom right. Dark enterprise palette, authoritative tone.
```

---

## Mermaid (optional — for tools that render diagrams)

```mermaid
flowchart LR
  U[Human buyer] --> UI[Buyer dashboard]
  UI --> H[Hermes Shopper]
  H --> R[Merchant registry]
  H --> ACP[Merchant ACP stores]
  ACP --> S[Stripe on merchant side only]
  U -->|confirms| H
  M[Human merchant] --> MUI[Merchant dashboard]
  MUI --> HM[Hermes Merchant]
  HM --> ACP
```

---

## Caption bank (for slides)

- *“Shopping agents are coming. This is how you let them in without handing them your wallet.”*
- *“ACP is the language. Hermes is the buyer. NemoClaw is the guardrail.”*
- *“Merchants publish once. Buyer agents discover forever.”*
- *“Confirm-to-buy isn’t a feature — it’s the contract with the human.”*

---

*Document version: summary — for image generation & pitch. Pair with `design-concept-technical.md` for engineering visuals.*
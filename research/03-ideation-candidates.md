# Ideation Candidates — HermesVision Project Directions

**Constraint applied:** "Nothing new except glue" + "Automate the annoying thing"
(theme explicitly invites connecting Stripe + NVIDIA + Hermes in new ways)

**13-day sprint, solo dev (default), theme = agents that earn/spend/run real operations, folder name HermesVision = likely CV-flavored business.**

---

## Candidate A — "ReceiptOps" — Vision-flavored AP automation

**Constraint:** Automate the annoying thing. AP/expense is universally painful.

**What it does:** Hermes agent with vision reads receipts/invoices from any source (photo, PDF, email forward). Categorizes, matches to PO, flags anomalies, files to a ledger, and triggers Stripe payments for approved vendor invoices — all within a per-merchant sandbox.

**Stack wiring:**
- **Nemotron 3 Ultra** — vision inference for OCR + field extraction (vendor, total, line items)
- **Stripe Skills (MCP)** — `customer.create`, `payment_intent.create`, `transfer.create` (Connect for multi-vendor payouts)
- **NemoClaw/OpenShell** — provider vault for Stripe RAK; network policy gates `POST /v1/payment_intents` to amounts ≤ policy limit
- **Hermes** — Discord trigger ("DM me a receipt"), memory across vendors, human-in-loop approval before spend

**Demo (60-90 sec):**
1. Drop a phone photo of a receipt into Discord
2. Agent reads vendor, line items, total; posts a structured expense card
3. User replies "approve"
4. Agent fires a real Stripe test-mode payment to the vendor (with Connect)
5. Receipt of payment lands back in Discord with a Stripe link

**Why it wins judging:**
- **Usefulness:** Every SMB has AP pain. "Fully automated company" angle is literal.
- **Viability:** Stripe Connect + RAK + NemoClaw policy = safe money movement demo.
- **Presentation:** Receipt → $$$ flow is intuitive on camera.

**Why it might lose:**
- B2B feel vs. consumer wow. Judges may want more spectacle.

**Time estimate:** 8–10 dev days + 2–3 days video.

---

## Candidate B — "CatalogQA" — Visual product compliance + Stripe-backed refunds

**Constraint:** Nothing new except glue. Pure plumbing.

**What it does:** Hermes agent scans e-commerce product photos for compliance (Amazon listing rules, Shopify policy violations, image quality). When a SKU fails, the agent can issue a Stripe refund per merchant policy — closing the loop without a human.

**Stack wiring:**
- **Nemotron 3 Ultra** — vision classification (label violations, missing required angles, etc.)
- **Stripe Skills** — `refund.create`, Connect for multi-merchant
- **NemoClaw/OpenShell** — per-merchant credentials in separate providers
- **Hermes** — scheduler runs nightly on a SKU feed

**Demo:** Live audit of 3 SKUs from a real (test) Shopify store → 1 refund triggered via Stripe test mode → agent posts the audit report to Discord.

**Why:** Pure plumbing, leverages every prize component, defensible business model.

**Why it might lose:** Less visually striking than other candidates.

---

## Candidate C — "ListingForge" — Photo-to-storefront

**Constraint:** High concept, low effort.

**What it does:** User sends 3 phone photos of a real local business. Hermes+vision generates a one-page Stripe Checkout landing page (copy, hours, services, photos), publishes to a generated subdomain, and the agent handles payments + booking confirmations.

**Demo (90 sec, all spectacle):**
- Phone photos of a fictional cafe → working Stripe-backed booking page in <60 sec
- Agent accepts a fake booking + payment via Stripe test mode
- Confirms via SMS/Discord

**Why:** Most "demo video-worthy" — visual before/after is viral.

**Why it might lose:** Less "fully automated company" — feels more like a one-shot tool.

---

## Candidate D — "SkillStarter" — Framework for Stripe-skilled agents

**Constraint:** Nothing new except glue, framework angle.

**What it does:** Open-source kit `stripe-agent-template` — scaffold a Hermes agent with Stripe MCP + NemoClaw policy + Nemotron routing in <5 min. Includes 3 working example agents (A, B, C above as templates).

**Why:** Theme explicitly invites "framework to accelerate enterprise functions." Most useful to community.

**Why it might lose:** Less flashy than a working product demo.

---

## My Pick: **A (ReceiptOps)**

Reasons:
1. **HermesVision → CV → OCR is the cleanest mapping.** Folder name isn't decorative; it's the sensory input.
2. **"Earn, spend, run real operations" → ReceiptOps does all three literally.** Receipt comes in (vision), agent categorizes (Nemotron), agent pays vendor (Stripe), all under guardrails (NemoClaw).
3. **AP pain is universal.** Judge relatability is high. No one is going to argue this isn't useful.
4. **Demo is real money movement in test mode.** Stripe $5,000 prize becomes instantly relevant — we can show actual PaymentIntent creation, not a mock.
5. **NemoClaw is genuinely needed, not decorative.** Financial ops justify the sandbox; judges will see the policy file and the provider vault in the demo.
6. **13-day scope is tight but doable.** Nemotron vision OCR can use off-the-shelf models for v1; Stripe MCP is one config line; NemoClaw onboarding is `nemohermes` alias + a policy YAML.

**Runner-up: C (ListingForge)** if the user wants pure video punch and is willing to skip the "run real operations" angle.

---

## Open Questions Before Planning

1. **Solo or pulling in teammates?** Discord submissions channel has team-formation threads.
2. **Does the user have a Stripe account ready?** Test-mode keys (`rk_test_*`) are enough for the demo.
3. **NVIDIA hardware access?** DGX Spark is the prize, but the demo doesn't need it. We can use CPU/laptop + cloud inference.
4. **What does "HermesVision" mean?** If it means something other than CV-flavored, candidates A/B/C all shift.
5. **Framework vs. product?** The theme explicitly invites both. ReceiptOps is product; SkillStarter is framework. Different prize-profiles appeal to different judges.
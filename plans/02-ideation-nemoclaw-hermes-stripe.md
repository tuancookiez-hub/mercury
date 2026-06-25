# Ideation Mode — NemoClaw + Hermes + Stripe Scoring Concepts

Date: 2026-06-17
Mode: brainstorming only — no implementation unlocked

## Core scoring hypothesis

The highest-point project is not "a Stripe app" and not "an agent demo". It is a demo where all three sponsor technologies are structurally necessary:

- **Hermes** decides, plans, invokes tools, and explains/audits the workflow.
- **NemoClaw/OpenShell** makes money-moving autonomy safe through sandboxing, provider credential injection, and network policy.
- **Stripe** supplies real economic/business rails: payments, Link approvals, Stripe Projects provisioning, MCP API operations, or MPP/HTTP-402 payment.

The judge should be able to pause the demo at any moment and see one of the three components doing something real.

---

## What the demo must prove

### Proof 1 — Agent can do useful work

Hermes receives a messy business instruction or artifact and turns it into structured action.

Examples:
- receipt/invoice photo
- vendor onboarding request
- priced API call
- "set up the tools this small business needs"

### Proof 2 — Money action is real but controlled

Stripe action occurs in test mode or official Stripe tooling, with object IDs/logs visible.

Examples:
- PaymentIntent created
- invoice created
- Link spend request created and approved
- Stripe Projects service provisioned
- MPP paid request completed

### Proof 3 — Sandbox is not decorative

NemoClaw/OpenShell prevents an unsafe action.

Examples:
- allowed Stripe endpoint succeeds
- disallowed Stripe endpoint is blocked
- wrong network destination is blocked
- raw credential is unavailable on disk
- policy file constrains outbound HTTP method/path

This blocked-action proof is probably the strongest differentiator.

---

## Candidate 1 — SpendOps Guardrail Agent

### One-liner

Hermes runs a business spend workflow through Stripe, while NemoClaw enforces what the agent is allowed to spend or call.

### Demo flow

1. User gives Hermes a request: "Pay this approved vendor invoice and log it."
2. Hermes extracts vendor, amount, purpose.
3. Hermes runs inside NemoClaw/OpenShell with Stripe restricted credentials injected at runtime.
4. Hermes creates a Stripe test-mode PaymentIntent / invoice / customer.
5. Hermes attempts a forbidden operation, e.g. refund/delete/customer-list/network call.
6. NemoClaw blocks it.
7. Hermes returns an audit report: allowed action succeeded, forbidden action blocked, Stripe object ID included.

### Why it scores

- Clear use of all three.
- The safety story is obvious.
- Easy to film.
- Less risky than full receipt OCR if time is tight.

### Risk

Might feel less visually exciting unless paired with receipt/image input.

---

## Candidate 2 — ReceiptOps with Policy-Proof Spend

### One-liner

Drop a receipt/invoice; Hermes extracts it, creates the Stripe-side business record, and pays/logs it under NemoClaw guardrails.

### Demo flow

1. Upload receipt/invoice image.
2. Hermes Vision/OCR extracts vendor, amount, line items.
3. Hermes asks for approval.
4. On approval, Hermes uses Stripe MCP / official payment tooling to create the payment/invoice record.
5. NemoClaw policy allows only the required Stripe endpoint and blocks an intentionally unsafe endpoint.
6. Hermes posts a clean spend report.

### Why it scores

- Most intuitive demo: messy receipt → controlled payment action.
- Strong "run real operations" feel.
- NemoClaw feels justified because financial data + money movement need a sandbox.

### Risk

OCR/vision can become a distraction. Keep v1 fields simple: vendor, amount, date, category.

---

## Candidate 3 — Agentic Vendor Onboarding

### One-liner

Hermes provisions a vendor/customer workflow using Stripe Projects and Stripe MCP, while NemoClaw safely contains credentials and network access.

### Demo flow

1. User: "Set up a vendor onboarding pipeline for a new contractor."
2. Hermes provisions a dependency using Stripe Projects, e.g. database/SMS/sandbox if available.
3. Hermes creates Stripe customer/vendor/payment objects.
4. NemoClaw policy proves only approved provisioning/payment domains are reachable.
5. Hermes emits final onboarding checklist + audit.

### Why it scores

- Shows "run real operations" beyond just payments.
- Stripe Projects is an official Hermes payments skill, so this hits the Hermes skill angle hard.

### Risk

Stripe Projects provider availability may be rough; Windows support is weaker. Use only if tooling works quickly.

---

## Candidate 4 — MPP Paywall Scout

### One-liner

Hermes discovers an HTTP-402 paid API, evaluates price/policy, pays it through MPP/Stripe Link, and NemoClaw enforces maximum spend/network policy.

### Demo flow

1. User asks Hermes to retrieve data from a paid API endpoint.
2. Endpoint returns HTTP 402 with `www-authenticate`.
3. Hermes decodes the challenge.
4. Stripe Link / MPP flow requests user approval.
5. Paid request succeeds.
6. NemoClaw blocks attempts outside allowed endpoint/spend.

### Why it scores

- Very aligned with "agents that spend".
- More novel than ordinary Stripe checkout.

### Risk

Depends on available demo MPP endpoint and Stripe Link regional constraints.

---

## Ranking

### Best overall: Candidate 2 — ReceiptOps with Policy-Proof Spend

Why:
- Most memorable demo loop.
- Visual input makes HermesVision name meaningful.
- Stripe action is concrete.
- NemoClaw has a real security reason.

### Safest fallback: Candidate 1 — SpendOps Guardrail Agent

Why:
- Less dependency risk.
- Still cleanly showcases all three.
- Can be built as a core first, then add receipt OCR if time permits.

### Most sponsor-skill-specific: Candidate 3 — Vendor Onboarding

Why:
- Uses official Hermes `stripe-projects` skill angle.
- Good if Stripe Projects works smoothly in environment.

### Most novel: Candidate 4 — MPP Paywall Scout

Why:
- HTTP-402/Machine Payments is very hackathon-flavored.
- Higher integration risk.

---

## Recommended final concept

Build **ReceiptOps Guardrail Agent**:

> A Hermes-powered spend operator that reads a receipt or invoice, creates the appropriate Stripe test-mode business/payment record, and runs inside NemoClaw/OpenShell so Stripe credentials, network access, and unsafe money actions are sandboxed and auditable.

### MVP path

1. Text invoice input first, not image.
2. Stripe MCP PaymentIntent/customer/invoice action.
3. NemoClaw policy proof: allow required Stripe endpoint, block forbidden call.
4. Hermes audit report.
5. Add image/receipt input if core path works.
6. Add Stripe Link / MPP / Projects only if time remains.

### Why this MVP sequence

It prevents the project from dying on vision/OCR or Link regional constraints. The core win is the triad:

**Hermes operates → Stripe acts → NemoClaw constrains.**

---

## Demo title ideas

1. **ReceiptOps Guardrail**
2. **SpendOps Sandbox**
3. **Hermes Spend Guardian**
4. **PolicyPay Agent**
5. **NemoPay Ops**

My pick: **ReceiptOps Guardrail** — clear, business-readable, and signals safety.

---

## Tagline ideas

1. "An AI spend operator that can pay — but only inside policy."
2. "Hermes runs business payments; NemoClaw keeps it honest; Stripe moves the money."
3. "Autonomous spend, sandboxed by design."
4. "Receipt in, Stripe record out, policy proof attached."

My pick:

> Hermes runs business payments; NemoClaw keeps it honest; Stripe moves the money.

---

## Open design choices

1. Stripe primitive for MVP:
   - PaymentIntent
   - Invoice
   - Customer + invoice item
   - Link spend request

2. NemoClaw proof style:
   - blocked network endpoint
   - blocked filesystem credential access
   - blocked overbroad Stripe action

3. Input style:
   - text invoice first
   - PDF invoice
   - receipt photo
   - Discord/Telegram upload

4. Output style:
   - terminal audit report
   - markdown report
   - simple web dashboard
   - Discord message

## Suggested next ideation deep dives

- "Deepen the demo script"
- "Compare PaymentIntent vs Invoice vs Link for scoring"
- "Design the NemoClaw policy proof"
- "Design the 90-second video storyboard"
- "Scope the MVP for 48 hours"

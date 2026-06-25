# Direction Lock — Showcase NemoClaw + Hermes + Stripe

Date: 2026-06-17

## Decision

The project should optimize for hackathon points by making the sponsor stack visibly central:

1. **NemoClaw / OpenShell** — secure runtime, policy sandbox, credential injection, network guardrails
2. **Hermes Agent** — autonomous operator / planner / executor using skills + MCP
3. **Stripe** — payments, provisioning, agent spend, or machine-payment flows

This is better than building a generic app that merely calls one sponsor API.

## Thesis

> A real agent should be able to run business operations involving money, but it must do so inside a sandbox that can enforce spend boundaries, credential boundaries, and network boundaries.

The demo should show Hermes performing a useful operational task while NemoClaw constrains what it can do and Stripe provides the money/business substrate.

## Judging Strategy

The submission should make the integration obvious in the first 30 seconds:

- **Hermes** is the visible agent interface and reasoning layer.
- **NemoClaw/OpenShell** is the trust layer: no raw Stripe secret on disk, policy-scoped network access, auditable command execution.
- **Stripe** is the business/payment layer: Link, MCP, Stripe Projects, PaymentIntents, invoices, or HTTP-402/Machine Payments.

## Recommended Project Shape

Build a small but concrete "agentic business operator" rather than a broad platform.

### Best candidate: ReceiptOps / SpendOps Agent

A Hermes agent that receives a business purchase/receipt/task, classifies it, creates or updates Stripe business objects, and when payment/provisioning is needed, executes through Stripe tooling inside NemoClaw policy constraints.

Possible demo loop:

1. User gives Hermes a task: "Set up this mini vendor operation and pay/provision what it needs."
2. Hermes plans the operation.
3. NemoClaw launches Hermes inside a sandbox with restricted credentials and network policy.
4. Hermes uses Stripe MCP / official payments skill path:
   - Create customer / payment intent / invoice / vendor object, OR
   - Use Stripe Link CLI for approved spend, OR
   - Use Stripe Projects to provision a dependency.
5. NemoClaw policy blocks unauthorized network calls or over-broad Stripe access.
6. Final output: audit log, Stripe object IDs, receipt/approval, and policy proof.

## Integration Priority

### Must-have

- Hermes is actually running the workflow, not just described in slides.
- Stripe is actually touched in test mode or via official Stripe tool output.
- NemoClaw/OpenShell actually constrains the environment, not just mentioned.

### Nice-to-have

- Stripe Link approval flow
- MPP / HTTP-402 payment flow
- Stripe Projects provisioning flow
- Vision/OCR receipt ingestion
- Dashboard showing policy-allowed vs policy-blocked actions

## Why this should score better

A normal Stripe app says: "I used Stripe."

This project says:

> "Hermes can operate a money-moving workflow, but NemoClaw gives it a hardened execution boundary and Stripe gives it real economic rails."

That directly matches the hackathon theme: agents that earn, spend, and run real operations.

## Immediate Next Step

Produce a concrete architecture + demo script that forces all three technologies to appear in the critical path.

Deliverables next:

1. `plans/02-demo-architecture.md`
2. `plans/03-build-plan.md`
3. `docs/nemoclaw-policy-sketch.yaml`
4. `docs/stripe-mcp-config-sketch.yaml`

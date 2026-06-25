# Hermes Official Payment / Stripe Skills — Corrected Research

Date: 2026-06-17

## Executive Summary

Hermes does **not** have one monolithic "Stripe skill". It has an **official optional payments cluster** with exactly three official skills in the current local Hermes checkout and skills hub:

1. `official/payments/stripe-link-cli`
2. `official/payments/stripe-projects`
3. `official/payments/mpp-agent`

Validation:

```bash
hermes skills search stripe
hermes skills search payments
hermes skills inspect official/payments/stripe-link-cli
hermes skills inspect official/payments/stripe-projects
hermes skills inspect official/payments/mpp-agent
```

Local docs checked:

```text
C:/Users/tuanc/AppData/Local/hermes/hermes-agent/website/docs/user-guide/skills/optional/payments/
├── payments-mpp-agent.md
├── payments-stripe-link-cli.md
└── payments-stripe-projects.md
```

`website/sidebars.ts` also lists only those three under `skills-optional-payments`.

Important correction to earlier note: the hackathon phrase "Stripe Skills for Hermes" maps to these official optional skills, not only generic Stripe MCP / `stripe/agent-toolkit`. Generic Stripe MCP is still useful for API operations, but the included Hermes payments cluster is more specifically about **agents buying things, provisioning SaaS, and paying HTTP 402 APIs**.

---

## Skill 1: `stripe-link-cli`

**Purpose:** Agent payments through Stripe Link.

**Official description:** "Agent payments via Stripe Link — cards, SPT, approvals."

### What it wraps

`@stripe/link-cli` — npm package confirmed:

```bash
npm view @stripe/link-cli version description bin --json
# version: 0.7.4
# bin: link-cli -> dist/cli.js
```

### What it enables

Hermes can complete purchases on the user's behalf using:

- **One-time-use virtual cards** for normal web checkout forms / Stripe Elements
- **Shared Payment Tokens (SPT)** for Machine Payments Protocol (MPP) merchants that advertise `method="stripe"`

Every spend is gated by approval in the Link mobile/web app. Hermes cannot self-approve.

### Trigger phrases

- "buy X"
- "pay for X"
- "make a purchase"
- "complete checkout"
- "get me a card"
- "connect my Link wallet"
- HTTP 402 response with `www-authenticate: ... method="stripe"`

### Install

```bash
npm install -g @stripe/link-cli
```

Or ad-hoc:

```bash
npx @stripe/link-cli ...
```

### Procedure shape

```bash
link-cli auth status
link-cli auth login --client-name "Hermes" --interval 5 --timeout 300
link-cli payment-methods list
link-cli shipping-address list
link-cli spend-request create ... --request-approval
link-cli spend-request retrieve <lsrq_id> --include card --output-file /tmp/link-card.json --format json
```

### Security rules

- Do **not** print card PAN to stdout.
- Always use `--output-file` when retrieving card details.
- Never `cat` / `read_file` the card file into agent context.
- Delete the card file after purchase.
- User approval in Link app is mandatory; MCP / CLI does not bypass it.

### MCP mode

`@stripe/link-cli --mcp` exposes the same commands as MCP tools over stdio.

Hermes registration from docs:

```bash
hermes mcp add stripe-link --command "npx" --args "@stripe/link-cli --mcp"
```

### Caveats

- US-only at the moment (Link account requirement).
- Upstream CLI says Windows unsupported; Hermes skill is gated `[linux, macos]`.
- This Windows host has Node/npm ready, but `link-cli` is not installed.

Current local check:

```bash
node --version  # v24.14.0
npm --version   # 11.9.0
link-cli --version  # command not found
```

---

## Skill 2: `stripe-projects`

**Purpose:** Provision SaaS services and sync credentials into a project.

**Official description:** "Provision SaaS services + sync creds via Stripe Projects."

### What it wraps

Stripe CLI + Stripe Projects plugin.

It lets Hermes provision external services (examples from docs: Neon, Twilio, Vercel, Runloop), generate credentials, sync them into `.env`, and manage provider billing from one CLI.

### Trigger phrases

- "set up Neon / Twilio / Vercel"
- "provision Postgres / Redis / Twilio number"
- "create a database"
- "manage my stack credentials"
- "rotate this key"
- "upgrade my plan"
- "what providers can I add?"

### Prerequisites

- Stripe CLI installed
- Stripe Projects plugin installed
- Stripe account logged in via `stripe login`

### Install

macOS:

```bash
brew install stripe/stripe-cli/stripe
stripe plugin install projects
```

Linux:

```bash
# Install Stripe CLI per https://docs.stripe.com/stripe-cli/install
stripe plugin install projects
```

### Procedure shape

Run from the project root because it writes `.env` and `.projects/vault/vault.json` into CWD:

```bash
stripe projects init
stripe projects catalog
stripe projects add neon/postgres
stripe projects list
stripe projects upgrade <provider>
stripe projects remove <provider>
stripe projects rotate <provider>
```

### Security / billing rules

- Check `.gitignore` before use. `.env` writes are real plaintext credential writes.
- `.projects/vault/vault.json` is per-project encrypted credential state.
- Adding/upgrading services can create real provider bills.
- Removing from Stripe Projects may not always destroy the underlying resource; verify provider dashboard for costly services.

### Caveats

- Skill gated `[linux, macos]`; docs note Stripe CLI itself is cross-platform, but the payments cluster is not mature on Windows.
- This Windows host does **not** currently have Stripe CLI installed.

Current local check:

```bash
stripe --version  # command not found
```

---

## Skill 3: `mpp-agent`

**Purpose:** Pay HTTP 402 APIs through Machine Payments Protocol (MPP).

**Official description:** "Pay HTTP 402 APIs via Machine Payments Protocol (MPP)."

### What it wraps

MPP clients distributed via npm. The skill recommends choosing the lightest client:

| Tool | When |
|---|---|
| `link-cli` | User has Stripe Link, or 402 challenge advertises `method="stripe"` |
| Tempo Wallet | Persistent spend controls + service discovery |
| Privy Agent CLI | Multi-chain wallets, browser-based funding |
| AgentCash | 300+ pre-priced APIs via USDC.e balance |
| `mppx` | Dev/debugging, smallest dependency surface |

`mppx` npm package confirmed:

```bash
npm view mppx version description bin --json
# version: 0.7.0
# bin: mppx -> ./dist/bin.js
```

### Trigger conditions

- Merchant API returns `HTTP 402 Payment Required` with `www-authenticate`
- User asks to "pay per request"
- User asks to use Tempo / Privy / AgentCash
- Stripe Link SPT was generated and needs to be attached to a 402 challenge

### Fastest path: `mppx`

```bash
npm install -g mppx
mppx account create
curl -i <url>       # inspect 402 challenge
mppx <url>          # pay GET
mppx <url> --method POST --data '<json>'
mppx <url> -v       # inspect receipt
```

### Decision rule

- If `www-authenticate` advertises `method="stripe"`, prefer `stripe-link-cli` / `link-cli mpp pay`.
- If it advertises Tempo or other wallet methods, use `mppx`, Tempo, Privy, or AgentCash accordingly.
- If 402 lacks usable payment challenge headers, stop; do not guess.

### Caveats

- Wallet keys must never enter agent context.
- Some zero-amount challenges are valid and only require proof credentials.
- Server-side MPP is a separate problem; this skill is for client-side paying, not adding 402 support to our own API.

---

## Relation to Generic Stripe MCP / Agent Toolkit

Separate but complementary:

### Generic Stripe MCP

Hermes native MCP can connect to Stripe MCP:

```yaml
mcp_servers:
  stripe:
    url: "https://mcp.stripe.com"
    headers:
      Authorization: "Bearer ***"
    tools:
      exclude: [delete_customer, refund_payment]
```

Local package confirmed:

```bash
npm view @stripe/mcp version description bin --json
# version: 0.3.3
# description: A command line tool for setting up Stripe MCP server
# bin: mcp -> dist/index.js
```

For local MCP:

```bash
npx -y @stripe/mcp --api-key=YOUR_STRIPE_SECRET_KEY
```

This is best for direct Stripe API operations (customers, PaymentIntents, refunds, etc.) using Restricted API Keys.

### Stripe Agent Toolkit

`stripe/agent-toolkit` is Python/TypeScript function-calling tooling for frameworks like OpenAI Agents SDK, LangChain, CrewAI, Vercel AI SDK. Useful if we build a standalone app, but Hermes' native MCP path is cleaner for the agent itself.

---

## Hackathon Implication

The official Hermes payments cluster maps very neatly to the hackathon phrase:

> agents that can earn, spend, and run real operations

| Hackathon action | Best Hermes/Stripe route |
|---|---|
| Agent **spends** money on web checkout | `stripe-link-cli` |
| Agent pays priced API calls | `mpp-agent` via `link-cli` SPT or `mppx` |
| Agent provisions SaaS infrastructure | `stripe-projects` |
| Agent manages Stripe business API objects | Generic Stripe MCP |
| Agent receives/handles payment events | Hermes webhooks + Stripe webhook events |

For a strong demo, use at least **two** of the official skills:

1. `stripe-projects` to provision an operational dependency (e.g. Neon DB / Twilio SMS / Runloop sandbox)
2. `stripe-link-cli` or `mpp-agent` to make an agent-approved purchase / API payment

Then add generic Stripe MCP for business-side objects (customer, invoice, PaymentIntent), if needed.

---

## Current Local Readiness

Available:

```bash
node --version  # v24.14.0
npm --version   # 11.9.0
npx --version   # 11.9.0
```

Missing:

```bash
stripe --version    # command not found
link-cli --version  # command not found
```

MCP servers currently configured:

```text
brave-search
tavily
```

No Stripe MCP server configured yet.

Payment skills are **not installed locally** (`hermes skills list | grep -iE 'stripe|mpp|payment'` found none). They are official and installable:

```bash
hermes skills install official/payments/stripe-link-cli
hermes skills install official/payments/stripe-projects
hermes skills install official/payments/mpp-agent
```

Given Windows caveats, for actual execution I recommend either:

1. Use WSL2/Linux for the payments demo, or
2. Treat Windows as planning/dev shell and run payment tooling inside an OpenShell/NemoClaw Linux sandbox.

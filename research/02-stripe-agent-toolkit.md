# Stripe Skills for Hermes — Research Notes

**Primary sources:**
- Stripe Agent Toolkit: https://github.com/stripe/agent-toolkit (MIT)
- Stripe MCP server: https://docs.stripe.com/mcp, https://mcp.stripe.com
- Stripe AI landing: https://docs.stripe.com/agents

## TL;DR for Hackathon

"Stripe Skills for Hermes" is the hackathon framing for **two pre-existing things** that Hermes already supports out-of-the-box:

1. **Stripe MCP server** (`https://mcp.stripe.com` or local `npx -y @stripe/mcp`)
2. **`@stripe/agent-toolkit`** (Python + TypeScript SDK with function-calling tools)

Hermes has a native MCP client (see `mcp` skill in user's catalog). So the wiring is essentially: **add Stripe MCP server to Hermes' MCP config → done**.

## Key Facts

### What ships

Three SDKs in `stripe/agent-toolkit`:

| Package | Use |
|---|---|
| `@stripe/agent-toolkit` (Python + TS) | Function-calling integration with OpenAI Agent SDK, LangChain, CrewAI, Vercel AI SDK |
| `@stripe/ai-sdk` | Vercel AI SDK integration (chat UI billing) |
| `@stripe/token-meter` | Metering for OpenAI/Anthropic/Gemini (charge per token) |

### The MCP server — cleanest path for Hermes

- **Remote (OAuth):** `https://mcp.stripe.com` — Stripe hosts it, OAuth-secured
- **Local:** `npx -y @stripe/mcp --api-key=YOUR_STRIPE_SECRET_KEY`
- Permissions controlled by **Restricted API Key (RAK, `rk_*`)** — tool availability = RAK permission scope
- "See MCP docs for list of supported methods" → https://docs.stripe.com/mcp

This means **Stripe Skills for Hermes** can be as simple as:

```yaml
# hermes mcp config
mcp_servers:
  stripe:
    url: https://mcp.stripe.com
    auth: oauth
```

OR for tighter scope:

```yaml
mcp_servers:
  stripe:
    command: npx
    args: ["-y", "@stripe/mcp", "--api-key=${STRIPE_RK_TEST}"]
```

### What the toolkit can do

Built on top of stripe-python + stripe-node SDKs. Examples:
- Create charges / PaymentIntents
- Create customers / subscriptions
- Stripe Connect (multi-party) — `context.account = "acct_123"`
- Refunds, disputes, payouts
- Token metering (charge customers for AI usage)
- Invoice creation + payment

### Restricted API Keys are critical

Stripe's docs are explicit: **use a Restricted API Key (`rk_*`), not the full secret key**. Tool availability = permissions on the RAK. This means:
- Build the demo with `rk_test_...` that only allows `charge.create` + `customer.read`
- Agent physically cannot drain the account or query customer PII beyond scope
- Pairs naturally with OpenShell provider vault (key never on disk)

## Caveats / Open Questions

1. **No `stripe-skills` repo under `NousResearch`.** I checked the org — it doesn't exist yet. So "Stripe Skills for Hermes" is either (a) brand-new code shipping with the hackathon, (b) a thin Hermes wrapper over `@stripe/mcp`, or (c) just marketing for using the existing MCP server with Hermes.
2. **What MCP methods are exposed?** Need to check `https://docs.stripe.com/mcp` method list.
3. **Nemotron 3 Ultra integration:** is it exposed as an MCP inference endpoint? Or just a model name in `openshell inference set --model`? Need to confirm.

## What this means for the hackathon

- ✅ **Stripe Skills is low-friction.** No API to build from scratch — wrap MCP server in a Hermes skill + write a 1-page `SKILL.md` describing the workflow.
- ✅ **Token-metering is a unique angle.** Stripe can CHARGE customers based on agent token usage. An agent that bills its own callers is a clean "earn" story.
- ✅ **Restricted keys + OpenShell provider vault = safe-to-demo.** Judges can poke at the demo without fear.
- ⚠️ **Real Stripe calls require a real account.** Test mode is fine for demo, but the "earn" story needs at least one end-to-end real-money flow described (even if not executed).
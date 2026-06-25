# ⚠️ OUTDATED — DO NOT FOLLOW THIS FOR NEW WORK

> This script describes the old single-merchant CLI demo. The project pivoted to two-sandbox AI-to-AI ACP commerce with a web dashboard. The new demo will be scripted in `scripts/demo.sh` and documented in `plans/10-two-sandbox-ai-to-ai-commerce.md`.

# Demo Video Script — Hermes Shopper (75 seconds)

## Setup before recording

```bash
# Terminal 1: Start ACP server
cd /mnt/f/HermesVision/NousHackathon
python src/merchant/acp_server.py

# Terminal 2: Run demo commands (this is what you record)
cd /mnt/f/HermesVision/NousHackathon
```

## Recording script

### Part 1: Consumer Mode (0:00 — 0:40)

**[0:00]** Title card (text overlay):
```
Hermes Shopper
AI Shopping Agent — ACP + NemoClaw + Stripe
```

**[0:03]** Type and run:
```bash
python src/consumer/shopper.py "I want to buy a keyboard under RM200"
```

**[0:08]** Output shows:
- 3 keyboards found via ACP
- Price comparison (ACP vs Shopee/Lazada)
- NemoClaw blocks non-ACP payment rails
- Best value selected (Redragon K552 at RM89)
- NemoClaw policy check: ✅ Approved
- Stripe payment: ✅ succeeded
- Audit report generated

**[0:35]** Show audit report:
```bash
cat docs/audit_*.md | head -20
```

### Part 2: Enterprise Mode (0:40 — 1:05)

**[0:40]** Type and run:
```bash
python src/enterprise/procurement.py "Procure 50 keyboards, budget RM8000" --budget 8000 --qty 50
```

**[0:45]** Output shows:
- Supplier comparison table (bulk pricing)
- External references blocked by NemoClaw
- Total: RM4,450 for 50 units
- Savings: RM3,550 (44.4% under budget)
- NemoClaw policy: auto-approved
- Stripe payment: ✅ succeeded
- Enterprise audit report

### Part 3: NemoClaw + Architecture (1:05 — 1:15)

**[1:05]** Show NemoClaw policy:
```bash
cat config/nemoclaw-policy-consumer.yaml
```

**[1:10]** Show NemoClaw is installed:
```bash
nemohermes list
```

**[1:12]** End card:
```
Hermes Shopper
ACP + NemoClaw + Stripe + Hermes
NousResearch Hackathon 2026
```

## Tips for recording

1. Use a terminal with a dark theme and large font
2. Record at 1080p minimum
3. Type commands slowly enough to read
4. Pause briefly after each output so viewers can read it
5. Total length: 60-90 seconds
6. No voiceover needed — text overlay is sufficient
7. If a command takes time, edit it in post to speed up

## Alternative: screen recording with narration

If you want voiceover:

```
[0:00] "I built Hermes Shopper — an AI shopping agent that uses Stripe's Agentic Commerce Protocol, sandboxed by NVIDIA NemoClaw."

[0:05] "In consumer mode, I tell Hermes I want a keyboard under RM200. It searches ACP merchants, compares prices with Shopee and Lazada, and notes that non-ACP merchants are blocked by NemoClaw policy."

[0:20] "It selects the best ACP option at RM89, passes the NemoClaw budget check, and processes payment via Stripe."

[0:30] "In enterprise mode, I ask it to procure 50 keyboards with a RM8,000 budget. It finds bulk suppliers, shows a comparison table, and auto-approves the RM4,450 order — saving 44% under budget."

[0:45] "NemoClaw enforces network policies, budget limits, and credential injection. Stripe handles the payment. Hermes makes the decisions."

[0:55] "ACP — Stripe's Agentic Commerce Protocol — is the open standard that makes agent-driven commerce possible."

[1:00] "Hermes Shopper. ACP + NemoClaw + Stripe."
```

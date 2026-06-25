#!/bin/bash
# ============================================================
# AI-to-AI ACP Commerce Demo
# ============================================================
# This script demonstrates the full two-merchant AI-to-AI commerce flow:
#   1. Start all servers (registry + Bob + Alice)
#   2. Discover merchants via registry
#   3. Search and compare products across both merchants
#   4. Check budget policy
#   5. Auto-pay purchase from Bob's PC Parts (keyboard)
#   6. Auto-pay purchase from Alice's Office Supplies (pen set)
#   7. Generate audit reports
#   8. Show both merchant dashboards with orders
# ============================================================

set -e
cd "$(dirname "$0")/.."
export REGISTRY_HOST=127.0.0.1

echo "╔══════════════════════════════════════════════════════════╗"
echo "║     AI-to-AI ACP Commerce Demo — NousHackathon           ║"
echo "║     Hermes Buyer Agent ↔ ACP Merchants ↔ Stripe           ║"
echo "╚══════════════════════════════════════════════════════════╝"
echo ""

# --- Step 1: Verify servers are running ---
echo "▶ Step 1: Verifying servers..."
REGISTRY_OK=$(curl -sf http://127.0.0.1:8090/health 2>/dev/null || echo "FAIL")
BOB_OK=$(curl -sf http://127.0.0.1:8081/health 2>/dev/null || echo "FAIL")
ALICE_OK=$(curl -sf http://127.0.0.1:8082/health 2>/dev/null || echo "FAIL")

if [[ "$REGISTRY_OK" == "FAIL" || "$BOB_OK" == "FAIL" || "$ALICE_OK" == "FAIL" ]]; then
    echo "  Starting servers..."
    bash scripts/start_servers.sh &
    sleep 5
else
    echo "  ✓ Registry: online"
    echo "  ✓ Bob's PC Parts: online"
    echo "  ✓ Alice's Office Supplies: online"
fi
echo ""

# --- Step 2: Discover merchants ---
echo "▶ Step 2: Discovering ACP merchants..."
python src/hermes-skills/shopper/scripts/discover_merchants.py 2>&1 | \
    python -c "
import sys, json
d = json.load(sys.stdin)
print(f'  Registry: {d[\"registry\"]}')
print(f'  Total merchants: {d[\"total_merchants\"]}')
print(f'  Online merchants: {d[\"online_merchants\"]}')
for m in d['merchants']:
    status = '✓ online' if m['online'] else '✗ offline'
    print(f'    {m[\"name\"]} ({m[\"id\"]}) — {status}')
"
echo ""

# --- Step 3: Compare products across merchants ---
echo "▶ Step 3: Cross-merchant product comparison..."
for query in "keyboard" "pen" "desk" "mouse"; do
    echo "  Searching for: $query"
    python src/hermes-skills/shopper/scripts/compare_products.py --query "$query" 2>&1 | \
        python -c "
import sys, json
d = json.load(sys.stdin)
if d['best_offer']:
    bo = d['best_offer']
    print(f'    → Best: {bo[\"title\"]} at {bo[\"cheapest_price_display\"]} from {bo[\"merchant_name\"]}')
else:
    print(f'    → No matches')
" 2>/dev/null || echo "    → No matches"
done
echo ""

# --- Step 4: Budget policy check ---
echo "▶ Step 4: Budget policy check..."
echo "  Consumer mode: RM89.00 keyboard purchase"
python src/hermes-skills/shopper/scripts/check_policy.py --mode consumer --amount 8900 2>&1 | \
    python -c "
import sys, json
d = json.load(sys.stdin)
print(f'    Allowed: {d[\"allowed\"]} | Reason: {d[\"reason\"]}')
"
echo ""

# --- Step 5: Auto-pay purchase from Bob's ---
echo "▶ Step 5: AI-to-AI purchase from Bob's PC Parts..."
echo "  Product: Redragon K552 Keyboard (RM89.00)"
BUY_RESULT=$(python src/hermes-skills/shopper/scripts/buy_product.py \
    --product-id prod_keyboard_redragon_k552 \
    --variant-id sku_redragon_k552_red \
    --quantity 1 \
    --merchant bobs-pc-parts \
    --auto-pay 2>&1)
echo "$BUY_RESULT" | python -c "
import sys, json
d = json.load(sys.stdin)
print(f'  Status: {d[\"status\"]}')
print(f'  Order ID: {d.get(\"order_id\", \"N/A\")}')
print(f'  Stripe PI: {d.get(\"stripe_payment_intent_id\", \"N/A\")}')
print(f'  Total: {d[\"total_display\"]}')
print(f'  Mode: {d.get(\"payment_mode\", \"standard\")}')
"
BOB_ORDER_ID=$(echo "$BUY_RESULT" | python -c "import sys,json; print(json.load(sys.stdin).get('order_id',''))")
echo ""

# --- Step 6: Auto-pay purchase from Alice's ---
echo "▶ Step 6: AI-to-AI purchase from Alice's Office Supplies..."
echo "  Product: Premium Gel Pen Set x2 (RM50.00)"
BUY_RESULT2=$(python src/hermes-skills/shopper/scripts/buy_product.py \
    --product-id prod_pen_set \
    --variant-id sku_pen_set_12 \
    --quantity 2 \
    --merchant alices-office-supplies \
    --auto-pay 2>&1)
echo "$BUY_RESULT2" | python -c "
import sys, json
d = json.load(sys.stdin)
print(f'  Status: {d[\"status\"]}')
print(f'  Order ID: {d.get(\"order_id\", \"N/A\")}')
print(f'  Stripe PI: {d.get(\"stripe_payment_intent_id\", \"N/A\")}')
print(f'  Total: {d[\"total_display\"]}')
print(f'  Mode: {d.get(\"payment_mode\", \"standard\")}')
"
ALICE_ORDER_ID=$(echo "$BUY_RESULT2" | python -c "import sys,json; print(json.load(sys.stdin).get('order_id',''))")
echo ""

# --- Step 7: Generate audit reports ---
echo "▶ Step 7: Generating audit reports..."
if [[ -n "$BOB_ORDER_ID" ]]; then
    python src/hermes-skills/shopper/scripts/get_audit.py \
        --order-id "$BOB_ORDER_ID" --merchant bobs-pc-parts \
        --mode consumer --query "keyboard under RM200" 2>&1 | \
        python -c "import sys,json; d=json.load(sys.stdin); print(f'  Bob audit: {d[\"filepath\"]}')"
fi
if [[ -n "$ALICE_ORDER_ID" ]]; then
    python src/hermes-skills/shopper/scripts/get_audit.py \
        --order-id "$ALICE_ORDER_ID" --merchant alices-office-supplies \
        --mode consumer --query "pen set" 2>&1 | \
        python -c "import sys,json; d=json.load(sys.stdin); print(f'  Alice audit: {d[\"filepath\"]}')"
fi
echo ""

# --- Step 8: Show dashboard URLs ---
echo "▶ Step 8: Merchant dashboards"
echo "  Bob's PC Parts:     http://127.0.0.1:8081/dashboard"
echo "  Alice's Office:     http://127.0.0.1:8082/dashboard"
echo "  Registry:           http://127.0.0.1:8090/merchants"
echo ""

# --- Summary ---
echo "╔══════════════════════════════════════════════════════════╗"
echo "║  DEMO COMPLETE                                           ║"
echo "║                                                          ║"
echo "║  ✓ 2 merchants discovered via ACP registry               ║"
echo "║  ✓ Cross-merchant product comparison                     ║"
echo "║  ✓ Budget policy enforced (consumer mode)                ║"
echo "║  ✓ Auto-pay purchase from Bob's (Stripe test mode)       ║"
echo "║  ✓ Auto-pay purchase from Alice's (Stripe test mode)     ║"
echo "║  ✓ Audit reports generated                               ║"
echo "║  ✓ Both merchant dashboards show real orders             ║"
echo "╚══════════════════════════════════════════════════════════╝"

"""
Enterprise mode — bulk procurement agent.

Usage:
    python src/enterprise/procurement.py "50 keyboards" --budget 8000
    python src/enterprise/procurement.py --interactive
"""

import sys
import os
import re
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agent import (
    discover_products, search_with_comparison, purchase,
    generate_audit_report, save_audit_report,
    ENTERPRISE_POLICY, BudgetPolicy,
)


def format_supplier_comparison(results, quantity, deadline=None):
    """Format multi-supplier comparison table for enterprise mode"""
    if not results:
        return "No suppliers found."

    lines = [
        f"\n📊 Supplier Comparison — {quantity} units\n",
        f"| # | Supplier         | Unit Price  | Total       | Available |",
        f"|---|------------------|-------------|-------------|-----------|",
    ]

    for i, r in enumerate(results, 1):
        v = r.product.cheapest_variant
        if not v:
            continue
        unit = r.acp_price
        total = unit * quantity
        seller = v.get("seller", {}).get("name", "Unknown")
        avail = "✅ In stock" if v["availability"]["available"] else "❌ Out of stock"
        lines.append(f"| {i} | {seller:16s} | RM{unit/100:.2f}     | RM{total/100:.2f}   | {avail} |")

    lines.append("")

    # External reference
    lines.append("📍 External Reference Prices (non-ACP, blocked by NemoClaw):")
    for r in results[:3]:
        if r.external_best:
            ext_total = r.external_best["price"] * quantity
            lines.append(f"   {r.external_best['source']}: RM{ext_total/100:.2f} total (RM{r.external_best['price']/100:.2f}/unit) — ❌ blocked")

    lines.append("")

    # Recommendation
    best = min(results, key=lambda r: r.acp_price * quantity)
    total = best.acp_price * quantity
    lines.append(f"💡 Recommendation: {best.product.cheapest_variant.get('seller', {}).get('name', 'Unknown')}")
    lines.append(f"   Product: {best.product.title}")
    lines.append(f"   Unit:    RM{best.acp_price/100:.2f}")
    lines.append(f"   Total:   RM{total/100:.2f}")

    return "\n".join(lines)


def parse_enterprise_request(text, budget=None, quantity=None, deadline=None):
    """Parse enterprise procurement request"""
    text_lower = text.lower()

    # Extract quantity
    if not quantity:
        qty_match = re.search(r'(\d+)\s*(units?|pcs?|items?|keyboards?|mice|mouses?|hubs?|webcams?|headsets?)', text_lower)
        if qty_match:
            quantity = int(qty_match.group(1))

    # Extract category/product
    query = None
    category = None
    if "keyboard" in text_lower:
        query = "keyboard"
        category = "keyboard"
    elif "mouse" in text_lower and "pad" not in text_lower:
        query = "mouse"
    elif "hub" in text_lower:
        query = "hub"
    elif "webcam" in text_lower:
        query = "webcam"
    elif "headset" in text_lower:
        query = "headset"

    # Extract budget
    if not budget:
        budget_match = re.search(r'rm\s*(\d+[,.]?\d*)', text_lower)
        if budget_match:
            budget = float(budget_match.group(1).replace(",", ""))

    # Extract deadline
    if not deadline:
        deadline_match = re.search(r'(january|february|march|april|may|june|july|august|september|october|november|december)\s*(\d+)', text_lower)
        if deadline_match:
            deadline = f"{deadline_match.group(1)} {deadline_match.group(2)}"

    return {
        "query": query,
        "category": category,
        "quantity": quantity or 1,
        "budget": budget,
        "deadline": deadline,
        "raw": text,
    }


def run_enterprise_mode(user_input, budget=None, quantity=None, deadline=None, auto_approve=False):
    """Run enterprise procurement flow"""
    parsed = parse_enterprise_request(user_input, budget, quantity, deadline)

    qty = parsed["quantity"]
    budget_myr = parsed["budget"]

    print(f"\n🏢 Hermes Shopper — Enterprise Mode")
    print(f"   Request:   {parsed['raw']}")
    print(f"   Item:      {parsed['query'] or 'unknown'}")
    print(f"   Quantity:  {qty} units")
    if budget_myr:
        print(f"   Budget:    RM{budget_myr:,.2f} (RM{budget_myr/qty:.2f}/unit max)")
    if parsed["deadline"]:
        print(f"   Deadline:  {parsed['deadline']}")
    print()

    # Search
    results = search_with_comparison(query=parsed["query"], category=parsed["category"])

    if not results:
        print("❌ No suppliers found.")
        return

    # Filter by per-unit budget
    if budget_myr:
        max_per_unit = int((budget_myr / qty) * 100)
        filtered = [r for r in results if r.acp_price <= max_per_unit]
        if not filtered:
            print(f"❌ No suppliers within budget (RM{budget_myr/qty:.2f}/unit max)")
            print(f"   Cheapest: {results[0].product.title} at RM{results[0].acp_price/100:.2f}/unit")
            return
        results = filtered

    # Show comparison table
    print(format_supplier_comparison(results, qty, parsed["deadline"]))

    # Select best option
    best = results[0]
    variant = best.product.cheapest_variant
    total_cents = best.acp_price * qty

    print(f"\n📦 Selected Supplier: {variant.get('seller', {}).get('name', 'Unknown')}")
    print(f"   Product:  {variant['title']}")
    print(f"   Unit:     RM{best.acp_price/100:.2f}")
    print(f"   Total:    RM{total_cents/100:.2f}")
    if budget_myr:
        savings = budget_myr - (total_cents / 100)
        print(f"   Budget:   RM{budget_myr:,.2f}")
        print(f"   Savings:  RM{savings:,.2f} ({savings/budget_myr*100:.1f}% under budget)")

    # Policy check
    policy = ENTERPRISE_POLICY
    check = policy.check(total_cents)
    print(f"\n🔒 NemoClaw Policy Check:")
    print(f"   Mode:              {policy.mode}")
    print(f"   Max transaction:   RM{policy.max_per_transaction/100:.2f}")
    print(f"   Max daily:         RM{policy.max_daily/100:.2f}")
    print(f"   Auto-approve < RM{policy.auto_approve_below/100:.2f}")
    print(f"   Approval > RM{policy.require_approval_above/100:.2f}")
    print(f"   Dual approval > RM{policy.require_dual_approval_above/100:.2f}")
    print(f"   Result:  {'✅ Approved' if check['allowed'] else '❌ Blocked'}")
    print(f"   Reason:  {check['reason']}")

    if not check["allowed"]:
        print(f"\n❌ Purchase blocked by NemoClaw policy.")
        return

    # Approval flow
    if check.get("needs_approval") and not auto_approve:
        if check.get("needs_dual_approval"):
            print(f"\n⚠️  This order requires DUAL APPROVAL (above RM{policy.require_dual_approval_above/100:.2f})")
        else:
            print(f"\n⚠️  This order requires approval (above RM{policy.require_approval_above/100:.2f})")

        response = input("   Approve purchase? (yes/no): ").strip().lower()
        if response not in ("yes", "y"):
            print("   Purchase cancelled.")
            return

    # Purchase
    print(f"\n💳 Processing payment via Stripe (test mode)...")
    print(f"   Order: {qty} × {variant['title']}")
    print(f"   Total: RM{total_cents/100:.2f}")

    result = purchase(
        product_id=best.product.id,
        variant_id=variant["id"],
        quantity=qty,
    )

    if result.status == "confirmed":
        print(f"\n✅ Purchase successful!")
        print(f"   Order ID:      {result.order_id}")
        print(f"   Total:         RM{result.total_amount/100:.2f}")
        print(f"   Payment:       {result.payment_status}")
        if result.stripe_payment_intent_id:
            print(f"   Stripe PI:     {result.stripe_payment_intent_id}")
        print(f"   Items:         {qty} × {', '.join(result.product_names)}")
        if budget_myr:
            spent = result.total_amount / 100
            remaining = budget_myr - spent
            print(f"   Budget used:   {spent/budget_myr*100:.1f}%")
            print(f"   Remaining:     RM{remaining:,.2f}")
            retail_savings = (179 * qty) - spent  # rough retail comparison
            print(f"   vs Retail:     RM{retail_savings:,.2f} saved")

        # Audit report
        report = generate_audit_report(result, policy, parsed["raw"], results)
        path = save_audit_report(report)
        print(f"\n📋 Audit report saved to: {path}")
        print(f"   Compliance log ready for enterprise review.")
    else:
        print(f"\n❌ Purchase failed: {result.payment_status}")


def interactive_mode():
    """Interactive enterprise procurement mode"""
    print("=" * 60)
    print("  Hermes Shopper — Enterprise Procurement Mode")
    print("  Type 'exit' to quit, 'help' for commands")
    print("=" * 60)
    print()
    print("Example: 'Procure 50 keyboards, budget RM8000, delivery by July 1'")

    while True:
        try:
            user_input = input("\n🏢 Procurement request > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit"):
            break
        if user_input.lower() == "help":
            print("Format: <quantity> <item>, budget RM<amount>, delivery <date>")
            print("Example: 50 keyboards, budget RM8000, delivery July 1")
            continue

        run_enterprise_mode(user_input)


if __name__ == "__main__":
    args = sys.argv[1:]
    budget = None
    quantity = None
    user_input = None

    i = 0
    while i < len(args):
        if args[i] == "--budget":
            budget = float(args[i+1])
            i += 2
        elif args[i] == "--qty":
            quantity = int(args[i+1])
            i += 2
        elif args[i] == "--interactive":
            interactive_mode()
            sys.exit(0)
        else:
            user_input = " ".join(args[i:])
            break

    if user_input:
        run_enterprise_mode(user_input, budget=budget, quantity=quantity)
    else:
        interactive_mode()

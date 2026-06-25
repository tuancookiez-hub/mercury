"""
Consumer mode — conversational shopping agent.

Usage:
    python src/consumer/shopper.py "I want to buy a keyboard under RM200"
    python src/consumer/shopper.py --interactive
"""

import sys
import os
import json

# Add parent dirs to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agent import (
    discover_products, search_with_comparison, purchase,
    generate_audit_report, save_audit_report,
    CONSUMER_POLICY, BudgetPolicy,
)


def format_search_results(results, max_show=5):
    """Format search results for display"""
    if not results:
        return "No products found matching your criteria."

    lines = [f"Found {len(results)} products:\n"]
    for i, r in enumerate(results[:max_show], 1):
        star = "⭐" if i == 1 else f"{i}."
        lines.append(f"{star} {r.product.title}")
        lines.append(f"   ACP Price: {r.acp_price_display}")
        lines.append(f"   External:  {r.external_best_display}")
        lines.append(f"   Diff:      {r.savings_display}")
        v = r.product.cheapest_variant
        if v:
            opts = ", ".join(f"{o['name']}: {o['value']}" for o in v.get("variant_options", []))
            lines.append(f"   Options:   {opts}")
        lines.append("")

    if results:
        best = results[0]
        lines.append(f"💡 Best value: {best.product.title} at {best.acp_price_display}")
        if best.external_best and best.savings_vs_external and best.savings_vs_external > 0:
            lines.append(f"   Note: {best.external_best['source']} has it at {best.external_best_display}")
            lines.append(f"   But NemoClaw blocks non-ACP payment rails.")
            lines.append(f"   Surcharge for ACP/Stripe: {best.savings_display}")

    return "\n".join(lines)


def parse_user_request(text):
    """Parse natural language shopping request into structured query"""
    text_lower = text.lower()

    # Extract category
    category = None
    if "keyboard" in text_lower:
        category = "keyboard"
    elif "mouse" in text_lower and "pad" not in text_lower:
        category = "mouse"
    elif "mouse pad" in text_lower or "mousepad" in text_lower:
        category = "accessory"
    elif "hub" in text_lower or "usb-c" in text_lower or "usbc" in text_lower:
        category = "accessory"
    elif "webcam" in text_lower or "camera" in text_lower:
        category = "accessory"
    elif "headset" in text_lower or "headphone" in text_lower:
        category = "accessory"

    # Extract query keywords
    query = None
    if "keyboard" in text_lower:
        query = "keyboard"
    elif "mouse" in text_lower and "pad" not in text_lower:
        query = "mouse"
    elif "hub" in text_lower:
        query = "hub"
    elif "webcam" in text_lower:
        query = "webcam"
    elif "headset" in text_lower:
        query = "headset"
    elif "mousepad" in text_lower or "mouse pad" in text_lower:
        query = "mouse pad"

    # Extract budget
    budget_cents = None
    import re
    budget_match = re.search(r'rm\s*(\d+)', text_lower)
    if budget_match:
        budget_cents = int(budget_match.group(1)) * 100

    return {
        "query": query,
        "category": category,
        "budget_cents": budget_cents,
        "raw": text,
    }


def run_consumer_mode(user_input, budget_cents=None, auto_buy=False):
    """Run consumer shopping flow"""
    parsed = parse_user_request(user_input)

    # Override budget if provided
    if budget_cents:
        parsed["budget_cents"] = budget_cents

    print(f"\n🛒 Hermes Shopper — Consumer Mode")
    print(f"   Request: {parsed['raw']}")
    if parsed["query"]:
        print(f"   Search:  {parsed['query']}")
    if parsed["budget_cents"]:
        print(f"   Budget:  RM{parsed['budget_cents'] / 100:.2f}")
    print()

    # Search
    results = search_with_comparison(query=parsed["query"], category=parsed["category"])

    if not results:
        print("❌ No products found.")
        return

    # Filter by budget
    if parsed["budget_cents"]:
        filtered = [r for r in results if r.acp_price <= parsed["budget_cents"]]
        if not filtered:
            print(f"❌ No products found under RM{parsed['budget_cents'] / 100:.2f}")
            print(f"   Cheapest available: {results[0].product.title} at {results[0].acp_price_display}")
            return
        results = filtered

    # Display results
    print(format_search_results(results))

    # Select best option
    best = results[0]
    variant = best.product.cheapest_variant

    if not variant:
        print("❌ No available variants for the best match.")
        return

    print(f"\n📦 Selected: {variant['title']}")
    print(f"   Price:   {best.acp_price_display}")
    print(f"   Product: {best.product.id}")
    print(f"   Variant: {variant['id']}")

    # Policy check
    policy = CONSUMER_POLICY
    if parsed["budget_cents"]:
        policy = BudgetPolicy(
            mode="consumer",
            max_per_transaction=parsed["budget_cents"],
            max_daily=parsed["budget_cents"] * 2,
            auto_approve_below=parsed["budget_cents"],
            require_approval_above=parsed["budget_cents"],
        )

    check = policy.check(best.acp_price)
    print(f"\n🔒 NemoClaw Policy Check:")
    print(f"   Mode:    {policy.mode}")
    print(f"   Amount:  RM{best.acp_price / 100:.2f}")
    print(f"   Result:  {'✅ Approved' if check['allowed'] else '❌ Blocked'}")
    print(f"   Reason:  {check['reason']}")

    if not check["allowed"]:
        print(f"\n❌ Purchase blocked by NemoClaw policy.")
        return

    # Purchase
    if check.get("needs_approval") and not auto_buy:
        print(f"\n⚠️  This purchase requires approval.")
        response = input("   Approve purchase? (yes/no): ").strip().lower()
        if response not in ("yes", "y"):
            print("   Purchase cancelled.")
            return

    print(f"\n💳 Processing payment via Stripe (test mode)...")
    result = purchase(
        product_id=best.product.id,
        variant_id=variant["id"],
        quantity=1,
    )

    if result.status == "confirmed":
        print(f"\n✅ Purchase successful!")
        print(f"   Order ID:    {result.order_id}")
        print(f"   Total:       RM{result.total_amount / 100:.2f}")
        print(f"   Payment:     {result.payment_status}")
        if result.stripe_payment_intent_id:
            print(f"   Stripe PI:   {result.stripe_payment_intent_id}")
        print(f"   Items:       {', '.join(result.product_names)}")

        # Generate audit report
        report = generate_audit_report(result, policy, parsed["raw"], results)
        path = save_audit_report(report)
        print(f"\n📋 Audit report saved to: {path}")
    else:
        print(f"\n❌ Purchase failed: {result.payment_status}")


def interactive_mode():
    """Interactive conversational mode"""
    print("=" * 60)
    print("  Hermes Shopper — Interactive Mode")
    print("  Type 'exit' to quit, 'help' for commands")
    print("=" * 60)
    print()

    while True:
        try:
            user_input = input("🛒 What would you like to buy? > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit", "bye"):
            print("Goodbye!")
            break
        if user_input.lower() == "help":
            print("Commands:")
            print("  <item description>  — Search and buy")
            print("  exit                — Quit")
            print()
            print("Examples:")
            print("  I want a keyboard under RM200")
            print("  Find me a gaming mouse")
            print("  Looking for a USB-C hub")
            continue

        run_consumer_mode(user_input)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if sys.argv[1] == "--interactive":
            interactive_mode()
        else:
            user_input = " ".join(sys.argv[1:])
            run_consumer_mode(user_input)
    else:
        interactive_mode()

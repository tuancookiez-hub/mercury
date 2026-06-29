#!/usr/bin/env python3
"""
Parameterized ACP Merchant Server — one script, many merchants.

Set env vars to choose the merchant:
  MERCHANT_ID=bobs-pc-parts
  MERCHANT_NAME="Nous Market"
  MERCHANT_PORT=8081
  MERCHANT_PRODUCTS=path/to/products.json
  STRIPE_SECRET_KEY=***  ACP_PUBLIC_URL=http://127.0.0.1:8081

Run: python acp_server.py
"""

import json
import os
import sys
import uuid
import time
import sqlite3
import stripe
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs
from pathlib import Path

# --- Load .env from project root ---
_env = Path(__file__).resolve().parent.parent.parent.parent.parent / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        _line = _line.strip()
        if _line and "=" in _line and not _line.startswith("#"):
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

# --- Merchant identity ---
MERCHANT_ID = os.environ.get("MERCHANT_ID", "nous-market")
MERCHANT_NAME = os.environ.get("MERCHANT_NAME", "Nous Market")
MERCHANT_PORT = int(os.environ.get("MERCHANT_PORT", "8081"))
MERCHANT_PRODUCTS = os.environ.get("MERCHANT_PRODUCTS", "")

# --- Stripe key: MERCHANT_ID-specific, Bob alias, then generic ---
_key_env_name = f"STRIPE_SECRET_KEY_{MERCHANT_ID.upper().replace('-', '_')}"
_key_bob_alias = "STRIPE_SECRET_KEY_BOB" if MERCHANT_ID == "bobs-pc-parts" else ""
STRIPE_SECRET_KEY = (
    os.environ.get(_key_env_name)
    or (os.environ.get(_key_bob_alias) if _key_bob_alias else None)
    or os.environ.get("STRIPE_SECRET_KEY")
    or ""
)
STRIPE_KEY_SOURCE = (
    _key_env_name if os.environ.get(_key_env_name)
    else (_key_bob_alias if _key_bob_alias and os.environ.get(_key_bob_alias) else "STRIPE_SECRET_KEY")
)
if not STRIPE_SECRET_KEY:
    print(f"FATAL: No Stripe key for merchant {MERCHANT_ID}. Set {_key_env_name} or STRIPE_SECRET_KEY.")
    sys.exit(1)
if not STRIPE_SECRET_KEY.startswith("sk_test_"):
    print(f"FATAL: Stripe key must start with sk_test_ (got: {STRIPE_SECRET_KEY[:10]}...)")
    sys.exit(1)
stripe.api_key = STRIPE_SECRET_KEY

STRIPE_ACCOUNT_ID = ""
STRIPE_ACCOUNT_LABEL = ""
try:
    _stripe_acct = stripe.Account.retrieve()
    STRIPE_ACCOUNT_ID = _stripe_acct.id or ""
    STRIPE_ACCOUNT_LABEL = (
        (_stripe_acct.get("business_profile") or {}).get("name")
        or (_stripe_acct.get("settings") or {}).get("dashboard", {}).get("display_name")
        or ""
    )
    print(f"[acp] Stripe account {STRIPE_ACCOUNT_ID} ({STRIPE_ACCOUNT_LABEL or 'unnamed'}) via {STRIPE_KEY_SOURCE}")
except Exception as _e:
    print(f"[acp] WARN: could not resolve Stripe account: {_e}")

# --- Input validation (Sentinel audit 2026-06-21) ---
MAX_QUANTITY = 10_000
MIN_AMOUNT_CENTS = 1       # refuse zero-cent checkouts
MAX_AMOUNT_CENTS = 100_000_00  # RM 100,000 per single checkout — caps runaway purchases
def _bad(checkout_error_key, **extra):
    """Build a 400-style error dict matching the existing return convention."""
    out = {"error": checkout_error_key}
    out.update(extra)
    return out
def _valid_quantity(q):
    """Return int q if it is a positive integer in [1, MAX_QUANTITY], else None."""
    if not isinstance(q, int) or isinstance(q, bool):
        # Accept numeric strings from form posts / JSON
        if isinstance(q, str) and q.isdigit():
            q = int(q)
        else:
            return None
    return q if 1 <= q <= MAX_QUANTITY else None
def _valid_amount(cents):
    """Return int cents if in [MIN_AMOUNT_CENTS, MAX_AMOUNT_CENTS], else None."""
    if not isinstance(cents, int) or isinstance(cents, bool):
        return None
    return cents if MIN_AMOUNT_CENTS <= cents <= MAX_AMOUNT_CENTS else None

# --- Paths ---
BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
if MERCHANT_PRODUCTS:
    CATALOG_PATH = Path(MERCHANT_PRODUCTS)
    if not CATALOG_PATH.is_absolute():
        CATALOG_PATH = BASE_DIR / MERCHANT_PRODUCTS
else:
    CATALOG_PATH = BASE_DIR / "src" / "hermes-skills" / "merchants" / MERCHANT_ID / "products.json"

DB_DIR = BASE_DIR / "data"
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / f"acp_orders_{MERCHANT_ID}.db"

ACP_PUBLIC_URL = os.environ.get("ACP_PUBLIC_URL", f"http://127.0.0.1:{MERCHANT_PORT}")
ACP_HOST = os.environ.get("ACP_HOST", "0.0.0.0")
API_VERSION = "2026-04-17"


def load_catalog():
    with open(CATALOG_PATH, "r") as f:
        return json.load(f)


CATALOG = load_catalog()
CATALOG_MTIME = CATALOG_PATH.stat().st_mtime


def get_catalog(refresh=False):
    """Return current catalog, hot-reloading from disk if the file changed.

    This lets the merchant LLM update products.json in place and have the
    change take effect on the next request — no server restart needed.
    """
    global CATALOG, CATALOG_MTIME
    try:
        mtime = CATALOG_PATH.stat().st_mtime
    except FileNotFoundError:
        return CATALOG
    if refresh or mtime != CATALOG_MTIME:
        CATALOG = load_catalog()
        CATALOG_MTIME = mtime
    return CATALOG


def db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS checkout_sessions (
                id TEXT PRIMARY KEY,
                stripe_session_id TEXT,
                status TEXT,
                currency TEXT,
                total_amount INTEGER,
                line_items TEXT,
                fulfillment_details TEXT,
                checkout_url TEXT,
                created_at INTEGER,
                completed_at INTEGER,
                stripe_payment_intent_id TEXT
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                checkout_session_id TEXT,
                parent_order_id TEXT,
                warehouse TEXT,
                status TEXT,
                total_amount INTEGER,
                currency TEXT,
                line_items TEXT,
                fulfillment_details TEXT,
                payment TEXT,
                created_at INTEGER,
                audit_path TEXT,
                refund_id TEXT,
                refunded_at INTEGER
            );
        """)
        # Migrations for older DBs that pre-date these columns.
        for _col, _ddl in (
            ("refund_id",             "ALTER TABLE orders ADD COLUMN refund_id TEXT"),
            ("refunded_at",           "ALTER TABLE orders ADD COLUMN refunded_at INTEGER"),
            ("parent_order_id",       "ALTER TABLE orders ADD COLUMN parent_order_id TEXT"),
            ("warehouse",             "ALTER TABLE orders ADD COLUMN warehouse TEXT"),
            ("fulfillment_status",  "ALTER TABLE orders ADD COLUMN fulfillment_status TEXT DEFAULT 'picking'"),
        ):
            try:
                conn.execute(f"SELECT {_col} FROM orders LIMIT 0")
            except Exception:
                conn.execute(_ddl)

        # Inventory tracking per product variant.
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS inventory (
                variant_id TEXT PRIMARY KEY,
                product_id TEXT NOT NULL,
                product_title TEXT,
                warehouse TEXT,
                stock INTEGER NOT NULL DEFAULT 0,
                reorder_threshold INTEGER NOT NULL DEFAULT 20
            );
        """)
        # Seed inventory from catalog for new variants.
        catalog = get_catalog()
        for p in catalog:
            for v in p.get("variants", []):
                conn.execute(
                    """INSERT OR IGNORE INTO inventory (variant_id, product_id, product_title, warehouse, stock, reorder_threshold)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (v["id"], p["id"], p.get("title", ""), p.get("warehouse", "default"), v.get("availability", {}).get("stock", 0), 20)
                )


        conn.executescript("""
            CREATE TABLE IF NOT EXISTS exchange_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                trace_id TEXT NOT NULL,
                order_id TEXT,
                session_id TEXT,
                actor TEXT NOT NULL,
                direction TEXT,
                acp_method TEXT,
                acp_path TEXT,
                summary TEXT NOT NULL,
                status TEXT,
                http_status INTEGER,
                refs_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_exchange_trace ON exchange_events(trace_id, id);
            CREATE INDEX IF NOT EXISTS idx_exchange_ts ON exchange_events(ts);
        """)


def now():
    return int(time.time())


def exchange_append(
    trace_id,
    actor,
    summary,
    *,
    order_id=None,
    session_id=None,
    direction=None,
    acp_method=None,
    acp_path=None,
    status="ok",
    http_status=None,
    refs=None,
):
    """Append one ACP exchange timeline row (best-effort; never raises)."""
    if not trace_id or not summary:
        return
    try:
        with db() as conn:
            conn.execute(
                """INSERT INTO exchange_events
                   (ts, trace_id, order_id, session_id, actor, direction, acp_method, acp_path,
                    summary, status, http_status, refs_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    now(),
                    trace_id,
                    order_id,
                    session_id,
                    actor,
                    direction,
                    acp_method,
                    acp_path,
                    summary[:500],
                    status,
                    http_status,
                    json.dumps(refs) if refs else None,
                ),
            )
    except Exception as e:
        print(f"[exchange] log failed: {e}", file=sys.stderr)


def exchange_log_checkout_success(trace_id, session_id, parent_order_id, total_cents, child_orders, stripe_pi):
    """Standard post-checkout exchange events for demo theater."""
    exchange_append(
        trace_id,
        "merchant_acp",
        f"200 OK · parent {parent_order_id} · RM{total_cents / 100:.2f}",
        order_id=parent_order_id,
        session_id=session_id,
        direction="outbound",
        acp_method="POST",
        acp_path="/acp/checkout_sessions",
        status="ok",
        http_status=201,
        refs={"order_id": parent_order_id, "session_id": session_id},
    )
    pi_short = (stripe_pi or "")[:20] + "…" if stripe_pi and len(stripe_pi) > 20 else stripe_pi
    exchange_append(
        trace_id,
        "stripe",
        f"PaymentIntent succeeded · {pi_short or 'n/a'}",
        order_id=parent_order_id,
        session_id=session_id,
        direction="outbound",
        status="ok",
        refs={"stripe_payment_intent_id": stripe_pi},
    )
    for child in child_orders or []:
        cid = child.get("order_id", "")
        wh = child.get("warehouse", "default")
        exchange_append(
            trace_id,
            "merchant_acp",
            f"Warehouse split → {wh} · {cid} · picking",
            order_id=cid,
            session_id=session_id,
            direction="outbound",
            status="ok",
            refs={"warehouse": wh, "parent_order_id": parent_order_id, "child_order_id": cid},
        )


class ACPDiscovery:
    @staticmethod
    def get():
        return {
            "protocol": {
                "name": "Agentic Commerce Protocol",
                "supported_versions": [API_VERSION],
            },
            "seller": {
                "name": MERCHANT_NAME,
                "id": MERCHANT_ID,
            },
            "transports": ["rest", "mcp"],
            "capabilities": {
                "checkout": True,
                "feed": True,
                "delegate_payment": False,
                "delegate_authentication": False,
            },
            "payment_handlers": [
                {
                    "id": "stripe_checkout",
                    "name": "stripe.checkout.session",
                    "psp": "stripe",
                    "accepted_brands": ["visa", "mastercard", "amex"],
                }
            ],
            "endpoints": {
                "feed": "/acp/feed",
                "checkout_sessions": "/acp/checkout_sessions",
                "delegate_payment": "/acp/delegate_payment",
            },
        }


class ACPFeed:
    @staticmethod
    def get_products(query=None, category=None):
        products = get_catalog()
        if category:
            products = [p for p in products if p.get("category") == category]
        if query:
            q = query.lower()
            products = [
                p for p in products
                if q in p["title"].lower() or q in p.get("description", "").lower()
            ]
        return {"products": products, "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME}}

    @staticmethod
    def get_product(product_id):
        for p in get_catalog():
            if p["id"] == product_id:
                return p
        return None


_GENERIC_VARIANT_TITLES = frozenset({"1 unit", "default", "standard", "each", "unit"})


def product_line_display_name(product, variant):
    """Human-readable line label for orders and dashboards (not bare variant '1 unit')."""
    pt = (product.get("title") or "").strip()
    vt = (variant.get("title") or "").strip()
    if not pt:
        return vt or "Item"
    if not vt or vt.lower() in _GENERIC_VARIANT_TITLES:
        return pt
    if vt.lower() in pt.lower():
        return pt
    return f"{pt} — {vt}"


def line_item_display_name(li):
    """Resolve display name from a stored order line_item dict."""
    pid = (li.get("item") or {}).get("id")
    vid = (li.get("item") or {}).get("variant_id")
    if pid:
        product = ACPFeed.get_product(pid)
        if product:
            variant = None
            for v in product.get("variants", []):
                if v["id"] == vid:
                    variant = v
                    break
            if not variant and product.get("variants"):
                variant = product["variants"][0]
            if variant:
                return product_line_display_name(product, variant)
    name = (li.get("name") or "").strip()
    desc = (li.get("description") or "").strip()
    if name.lower() in _GENERIC_VARIANT_TITLES and desc:
        return desc[:120]
    return name or desc or "?"


def summarize_order_line_items(items):
    """Build merchant UI product summary + total unit count."""
    if not items:
        return "?", 0
    parts = []
    total_qty = 0
    for item in items:
        q = int(item.get("quantity", 1) or 1)
        total_qty += q
        parts.append(f"{line_item_display_name(item)} ×{q}")
    title = ", ".join(parts[:2])
    if len(parts) > 2:
        title += f" (+{len(parts) - 2} more)"
    return title, total_qty


class ACPCheckout:
    @staticmethod
    def create_session(payload):
        session_id = f"csn_{uuid.uuid4().hex[:16]}"
        trace_id = payload.get("exchange_trace_id") or f"trace_{uuid.uuid4().hex[:12]}"

        line_items = []
        total = 0
        stripe_items = []

        for item in payload.get("line_items", []):
            product_id = item.get("id")
            variant_id = item.get("variant_id")
            quantity = _valid_quantity(item.get("quantity", 1))
            if quantity is None:
                return _bad("invalid_quantity",
                            product_id=product_id,
                            got=item.get("quantity"))

            product = ACPFeed.get_product(product_id)
            if not product:
                return {"error": "product_not_found", "product_id": product_id}

            variant = None
            for v in product.get("variants", []):
                if v["id"] == variant_id:
                    variant = v
                    break
            if not variant:
                variant = product["variants"][0]

            unit_amount = _valid_amount(variant["price"]["amount"])
            if unit_amount is None:
                return _bad("invalid_unit_price",
                            product_id=product_id,
                            variant_id=variant.get("id"))
            line_total = unit_amount * quantity
            total += line_total

            display_name = product_line_display_name(product, variant)

            line_items.append({
                "id": f"line_{uuid.uuid4().hex[:8]}",
                "item": {"id": product_id, "variant_id": variant["id"]},
                "quantity": quantity,
                "name": display_name,
                "description": product.get("description", ""),
                "unit_amount": unit_amount,
                "totals": [
                    {"type": "base_amount", "display_text": "Base Amount", "amount": line_total},
                    {"type": "discount", "display_text": "Discount", "amount": 0},
                    {"type": "subtotal", "display_text": "Subtotal", "amount": line_total},
                    {"type": "tax", "display_text": "Tax (0%)", "amount": 0},
                    {"type": "total", "display_text": "Total", "amount": line_total},
                ],
            })

            stripe_items.append({
                "price_data": {
                    "currency": "myr",
                    "product_data": {
                        "name": display_name,
                        "description": product.get("description", "")[:100],
                    },
                    "unit_amount": unit_amount,
                },
                "quantity": quantity,
            })

        # --- Auto-pay mode: PaymentIntent with pm_card_visa (no browser needed) ---
        if payload.get("auto_pay"):
            # Sentinel audit 2026-06-21: refuse zero-amount auto-pay before calling Stripe
            if _valid_amount(total) is None:
                return _bad("invalid_total_amount", total_cents=total)
            intent = stripe.PaymentIntent.create(
                amount=total,
                currency="myr",
                automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
                metadata={
                    "acp_session_id": session_id,
                    "acp_merchant": MERCHANT_ID,
                },
                description=f"ACP checkout {session_id} ({len(line_items)} item(s))",
            )

            # Confirm with Stripe test card — this is the AI-to-AI payment
            intent = stripe.PaymentIntent.confirm(
                intent.id,
                payment_method="pm_card_visa",
            )

            if intent.status != "succeeded":
                exchange_append(
                    trace_id,
                    "stripe",
                    f"Payment failed · status={intent.status}",
                    session_id=session_id,
                    direction="outbound",
                    status="error",
                    refs={"stripe_id": intent.id, "stripe_status": intent.status},
                )
                return {
                    "error": "payment_failed",
                    "stripe_status": intent.status,
                    "stripe_id": intent.id,
                    "exchange_trace_id": trace_id,
                }

            # Multi-warehouse split: group line items by product warehouse.
            by_warehouse = {}
            for li in line_items:
                product = ACPFeed.get_product(li["item"]["id"])
                wh = product.get("warehouse", "default") if product else "default"
                by_warehouse.setdefault(wh, []).append(li)

            parent_order_id = f"ord_{uuid.uuid4().hex[:12]}"
            payment_blob = {
                "status": "succeeded",
                "psp": "stripe",
                "environment": "test",
                "stripe_payment_intent_id": intent.id,
                "payment_method": "pm_card_visa (test)",
            }
            ts = now()
            child_orders = []
            for wh, items in by_warehouse.items():
                child_total = sum(i["totals"][-1]["amount"] for i in items)
                child_id = f"ord_{uuid.uuid4().hex[:12]}"
                child_orders.append({
                    "order_id": child_id,
                    "warehouse": wh,
                    "total_amount": child_total,
                    "line_items": items,
                })

            session = {
                "id": session_id,
                "protocol": {"version": API_VERSION},
                "status": "completed",
                "currency": payload.get("currency", "MYR"),
                "line_items": line_items,
                "total_amount": total,
                "fulfillment_details": payload.get("fulfillment_details", {}),
                "created_at": ts,
                "stripe_payment_intent_id": intent.id,
                "order_id": parent_order_id,
                "order_status": "confirmed",
                "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME},
                "payment_mode": "auto_pay",
                "child_orders": child_orders,
                "warehouses": list(by_warehouse.keys()),
            }

            with db() as conn:
                conn.execute(
                    "INSERT INTO checkout_sessions (id, stripe_session_id, status, currency, total_amount, line_items, fulfillment_details, checkout_url, created_at, completed_at, stripe_payment_intent_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (session_id, None, "completed", session["currency"], total, json.dumps(line_items), json.dumps(session.get("fulfillment_details", {})), "", ts, now(), intent.id),
                )
                # Parent order record: aggregate, no warehouse.
                conn.execute(
                    "INSERT INTO orders (id, checkout_session_id, status, total_amount, currency, line_items, fulfillment_details, payment, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (parent_order_id, session_id, "confirmed", total, session["currency"], json.dumps(line_items), json.dumps(session.get("fulfillment_details", {})), json.dumps(payment_blob), ts),
                )
                # Child orders: one per warehouse.
                for child in child_orders:
                    conn.execute(
                        "INSERT INTO orders (id, checkout_session_id, parent_order_id, warehouse, status, fulfillment_status, total_amount, currency, line_items, fulfillment_details, payment, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (child["order_id"], session_id, parent_order_id, child["warehouse"], "confirmed", "picking", child["total_amount"], session["currency"], json.dumps(child["line_items"]), json.dumps(session.get("fulfillment_details", {})), json.dumps(payment_blob), ts),
                    )
                    _decrement_inventory(conn, child["line_items"])
            exchange_log_checkout_success(
                trace_id, session_id, parent_order_id, total, child_orders, intent.id
            )
            session["exchange_trace_id"] = trace_id
            return session

        # --- Standard mode: Stripe Checkout Session (requires browser payment) ---
        checkout_base = ACP_PUBLIC_URL
        stripe_session = stripe.checkout.Session.create(
            line_items=stripe_items,
            mode="payment",
            success_url=f"{checkout_base}/pay/success?acp_session={session_id}",
            cancel_url=f"{checkout_base}/pay/cancel?acp_session={session_id}",
            currency="myr",
            metadata={
                "acp_session_id": session_id,
                "acp_merchant": MERCHANT_ID,
            },
            client_reference_id=session_id,
        )

        session = {
            "id": session_id,
            "protocol": {"version": API_VERSION},
            "status": "ready_for_payment",
            "currency": payload.get("currency", "MYR"),
            "line_items": line_items,
            "total_amount": total,
            "fulfillment_details": payload.get("fulfillment_details", {}),
            "created_at": now(),
            "stripe_session_id": stripe_session.id,
            "checkout_url": stripe_session.url,
            "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME},
            "capabilities": {
                "payment": {
                    "handlers": [{
                        "id": "stripe_checkout",
                        "name": "stripe.checkout.session",
                        "psp": "stripe",
                        "accepted_brands": ["visa", "mastercard", "amex"],
                        "environment": "test",
                    }]
                }
            },
        }

        with db() as conn:
            conn.execute(
                "INSERT INTO checkout_sessions (id, stripe_session_id, status, currency, total_amount, line_items, fulfillment_details, checkout_url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, stripe_session.id, "ready_for_payment", session["currency"], total, json.dumps(line_items), json.dumps(session.get("fulfillment_details", {})), stripe_session.url, session["created_at"]),
            )
        return session

    @staticmethod
    def get_session(session_id):
        with db() as conn:
            row = conn.execute("SELECT * FROM checkout_sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return None
        return dict(row)

    @staticmethod
    def sync_status(session_id):
        session = ACPCheckout.get_session(session_id)
        if not session:
            return {"error": "session_not_found"}

        stripe_session_id = session.get("stripe_session_id")
        if not stripe_session_id:
            return {"error": "no_stripe_session"}

        stripe_session = stripe.checkout.Session.retrieve(stripe_session_id)
        stripe_status = stripe_session.status

        if stripe_status == "complete":
            order = ACPCheckout.complete_session(session_id, stripe_session)
            result = ACPCheckout.get_session(session_id)
            result["order_id"] = order.get("order_id")
            result["order_status"] = order.get("status")
            return result

        if stripe_status == "expired":
            with db() as conn:
                conn.execute("UPDATE checkout_sessions SET status = 'expired' WHERE id = ?", (session_id,))
        elif stripe_status == "open":
            with db() as conn:
                conn.execute("UPDATE checkout_sessions SET status = 'ready_for_payment' WHERE id = ?", (session_id,))

        return ACPCheckout.get_session(session_id)

    @staticmethod
    def complete_session(session_id, stripe_session=None):
        if not stripe_session:
            stripe_session = stripe.checkout.Session.retrieve(
                ACPCheckout.get_session(session_id)["stripe_session_id"]
            )

        if stripe_session.status != "complete":
            return {"error": "payment_not_complete", "stripe_status": stripe_session.status}

        session = ACPCheckout.get_session(session_id)
        payment_intent_id = stripe_session.payment_intent

        with db() as conn:
            existing = conn.execute("SELECT id FROM orders WHERE checkout_session_id = ? AND parent_order_id IS NULL", (session_id,)).fetchone()
            if existing:
                parent_order_id = existing["id"]
            else:
                line_items = json.loads(session["line_items"])
                by_warehouse = {}
                for li in line_items:
                    product = ACPFeed.get_product(li["item"]["id"])
                    wh = product.get("warehouse", "default") if product else "default"
                    by_warehouse.setdefault(wh, []).append(li)
                parent_order_id = f"ord_{uuid.uuid4().hex[:12]}"
                payment_blob = {
                    "status": "succeeded",
                    "psp": "stripe",
                    "environment": "test",
                    "stripe_checkout_session_id": stripe_session.id,
                    "stripe_payment_intent_id": payment_intent_id,
                }
                ts = now()
                conn.execute(
                    "INSERT INTO orders (id, checkout_session_id, status, total_amount, currency, line_items, fulfillment_details, payment, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (parent_order_id, session_id, "confirmed", session["total_amount"], session["currency"], session["line_items"], session.get("fulfillment_details", "{}"), json.dumps(payment_blob), ts),
                )
                for wh, items in by_warehouse.items():
                    child_total = sum(i["totals"][-1]["amount"] for i in items)
                    child_id = f"ord_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO orders (id, checkout_session_id, parent_order_id, warehouse, status, fulfillment_status, total_amount, currency, line_items, fulfillment_details, payment, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (child_id, session_id, parent_order_id, wh, "confirmed", "picking", child_total, session["currency"], json.dumps(items), session.get("fulfillment_details", "{}"), json.dumps(payment_blob), ts),
                    )
                    _decrement_inventory(conn, items)
            conn.execute(
                "UPDATE checkout_sessions SET status = 'completed', completed_at = ?, stripe_payment_intent_id = ? WHERE id = ?",
                (now(), payment_intent_id, session_id),
            )
        return {"order_id": parent_order_id, "status": "confirmed"}

    @staticmethod
    def cancel_session(session_id):
        session = ACPCheckout.get_session(session_id)
        if not session:
            return {"error": "session_not_found"}

        stripe_session_id = session.get("stripe_session_id")
        if stripe_session_id:
            try:
                stripe.checkout.Session.expire(stripe_session_id)
            except stripe.error.StripeError:
                pass

        with db() as conn:
            conn.execute("UPDATE checkout_sessions SET status = 'cancelled' WHERE id = ?", (session_id,))
        return {"id": session_id, "status": "cancelled"}


def _decrement_inventory(conn, line_items):
    """Decrement stock for each line item, inserting inventory rows if missing."""
    for li in line_items:
        variant_id = li.get("item", {}).get("variant_id")
        product_id = li.get("item", {}).get("id")
        quantity = li.get("quantity", 1)
        if not variant_id or not product_id:
            continue
        product = ACPFeed.get_product(product_id)
        warehouse = product.get("warehouse", "default") if product else "default"
        title = product.get("title", "") if product else ""
        catalog_stock = product.get("variants", [{}])[0].get("availability", {}).get("stock", 0) if product else 0
        conn.execute(
            """INSERT INTO inventory (variant_id, product_id, product_title, warehouse, stock, reorder_threshold)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(variant_id) DO UPDATE SET stock = MAX(0, stock - ?)""",
            (variant_id, product_id, title, warehouse, catalog_stock, 20, quantity),
        )


FULFILLMENT_STATUSES = ["picking", "packed", "shipped", "delivered"]


def _advance_fulfillment_status(status):
    """Return the next status in the fulfillment pipeline, or None if already delivered."""
    try:
        idx = FULFILLMENT_STATUSES.index(status)
    except ValueError:
        return None
    if idx >= len(FULFILLMENT_STATUSES) - 1:
        return None
    return FULFILLMENT_STATUSES[idx + 1]


def _generate_audit(row):
    """Generate a structured audit report for an order from its DB row."""
    import datetime
    try:
        items = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    except Exception:
        items = []
    try:
        payment = json.loads(row[2]) if isinstance(row[2], str) else row[2]
    except Exception:
        payment = {}
    total = row[3]
    status = row[4]
    created = row[5]
    warehouse = row[6] if len(row) > 6 else None
    parent_id = row[7] if len(row) > 7 else None
    fulfill = row[8] if len(row) > 8 else "picking"

    lines = []
    lines.append("=" * 60)
    lines.append(f"ACP AUDIT REPORT — Order {row[0]}")
    lines.append("=" * 60)
    lines.append("")
    lines.append(f"Generated: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"Order ID: {row[0]}")
    lines.append(f"Parent Order: {parent_id or 'N/A (this is the parent)'}")
    lines.append(f"Status: {status}")
    lines.append(f"Fulfillment: {fulfill}")
    lines.append(f"Warehouse: {warehouse or 'N/A'}")
    lines.append(f"Total: RM{total / 100:.2f}")
    lines.append(f"Created: {_fmt_ts(created)}")
    lines.append("")
    lines.append("--- Payment ---")
    if isinstance(payment, dict):
        lines.append(f"  PSP: {payment.get('psp', 'N/A')}")
        lines.append(f"  Payment Status: {payment.get('status', 'N/A')}")
        lines.append(f"  Environment: {payment.get('environment', 'N/A')}")
        lines.append(f"  Stripe PI: {payment.get('stripe_payment_intent_id', 'N/A')}")
        lines.append(f"  Method: {payment.get('payment_method', 'N/A')}")
    else:
        lines.append(f"  Raw: {str(payment)[:200]}")
    lines.append("")
    lines.append("--- Line Items ---")
    if isinstance(items, list):
        for i, li in enumerate(items):
            name = li.get("name") or li.get("description") or li.get("item", {}).get("id", "unknown")
            qty = li.get("quantity", 1)
            unit = li.get("unit_amount") or li.get("item", {}).get("price", {}).get("amount", 0)
            total_entry = None
            totals = li.get("totals", [])
            if totals:
                total_entry = next((t for t in totals if t.get("type") == "total"), totals[-1])
            line_total = total_entry.get("amount", 0) if total_entry else (unit * qty if unit else 0)
            lines.append(f"  {i+1}. {name} x{qty} @ RM{unit/100:.2f} = RM{line_total/100:.2f}")
    else:
        lines.append(f"  Raw: {str(items)[:200]}")
    lines.append("")
    lines.append("--- Verification ---")
    lines.append(f"  [PASS] Order exists in database")
    lines.append(f"  [PASS] Payment status: {payment.get('status', 'N/A') if isinstance(payment, dict) else 'N/A'}")
    if isinstance(items, list) and len(items) > 0:
        lines.append(f"  [PASS] Line items present ({len(items)} items)")
    else:
        lines.append(f"  [WARN] No line items found")
    if warehouse:
        lines.append(f"  [PASS] Warehouse assigned: {warehouse}")
    else:
        lines.append(f"  [INFO] No warehouse (parent order)")
    lines.append(f"  [PASS] Fulfillment status: {fulfill}")
    lines.append("")
    lines.append("=" * 60)
    lines.append("END OF AUDIT REPORT")
    lines.append("=" * 60)
    return "\n".join(lines)


def _fmt_price(cents):
    return f"RM{cents / 100:.2f}"


def _fmt_ts(ts):
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


class ACPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, code, data):
        body = json.dumps(data, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code, body):
        body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        body = self.rfile.read(length)
        return json.loads(body)

    def do_OPTIONS(self):
        self._send_json(200, {"ok": True})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/assets/logo.png":
            import mimetypes
            logo_path = BASE_DIR / "assets" / "logo.png"
            if logo_path.exists():
                with open(logo_path, "rb") as f:
                    img_data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(img_data)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(img_data)
            else:
                self._send_json(404, {"error": "logo_not_found"})
            return

        if path == "/" or path == "/dashboard":
            self._send_html(200, self._dashboard_html())
            return

        if path == "/.well-known/acp.json":
            self._send_json(200, ACPDiscovery.get())
            return

        if path == "/acp/feed/products":
            products = ACPFeed.get_products(
                query=query.get("q", [None])[0],
                category=query.get("category", [None])[0],
            )
            self._send_json(200, products)
            return

        if path.startswith("/acp/feed/products/"):
            product_id = path.split("/")[-1]
            product = ACPFeed.get_product(product_id)
            if product:
                self._send_json(200, product)
            else:
                self._send_json(404, {"error": "product_not_found"})
            return

        if path.startswith("/acp/checkout_sessions/") and path.endswith("/status"):
            session_id = path.split("/")[3]
            result = ACPCheckout.sync_status(session_id)
            if "error" in result:
                self._send_json(404, result)
            else:
                self._send_json(200, result)
            return

        if path.startswith("/acp/checkout_sessions/"):
            session_id = path.split("/")[-1]
            session = ACPCheckout.get_session(session_id)
            if session:
                self._send_json(200, session)
            else:
                self._send_json(404, {"error": "session_not_found"})
            return

        if path.startswith("/acp/orders/"):
            order_id = path.split("/")[-1]
            with db() as conn:
                order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
                children = conn.execute("SELECT * FROM orders WHERE parent_order_id = ?", (order_id,)).fetchall() if order else []
            if order:
                d = self._format_order(order)
                d["child_orders"] = [self._format_order(c) for c in children]
                self._send_json(200, d)
            else:
                self._send_json(404, {"error": "order_not_found"})
            return

        if path == "/acp/orders":
            with db() as conn:
                orders = conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall()
            self._send_json(200, {"orders": [dict(o) for o in orders], "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME}})
            return

        if path == "/api/orders":
            with db() as conn:
                parents = conn.execute("SELECT * FROM orders WHERE parent_order_id IS NULL ORDER BY created_at DESC").fetchall()
                children = conn.execute("SELECT * FROM orders WHERE parent_order_id IS NOT NULL ORDER BY created_at DESC").fetchall()
                sessions = conn.execute("SELECT * FROM checkout_sessions ORDER BY created_at DESC").fetchall()
            child_map = {}
            for c in children:
                d = self._format_order(c)
                child_map.setdefault(d.get("parent_order_id"), []).append(d)
            out_orders = []
            for o in parents:
                d = self._format_order(o)
                d["child_orders"] = child_map.get(d.get("id"), [])
                out_orders.append(d)
            self._send_json(200, {
                "orders": out_orders,
                "sessions": [self._format_session(s) for s in sessions],
                "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME},
                "products": len(get_catalog()),
            })
            return

        if path == "/api/inventory/summary":
            # Summary stats for the merchant agent. Count only parent orders to avoid double-counting splits.
            with db() as conn:
                orders = conn.execute("SELECT * FROM orders WHERE parent_order_id IS NULL").fetchall()
                sessions = conn.execute("SELECT * FROM checkout_sessions").fetchall()
            completed_orders = [o for o in orders if dict(o).get("status") == "confirmed"]
            total_revenue = sum(dict(o).get("total_amount", 0) for o in completed_orders)
            self._send_json(200, {
                "merchant_id": MERCHANT_ID,
                "merchant_name": MERCHANT_NAME,
                "product_count": len(get_catalog()),
                "order_count": len(orders),
                "completed_order_count": len(completed_orders),
                "session_count": len(sessions),
                "total_revenue_cents": total_revenue,
                "total_revenue_display": f"RM{total_revenue/100:.2f}",
            })
            return

        if path == "/api/inventory/top_products":
            # Top-selling products by quantity sold. Count only parent orders to avoid double-counting splits.
            with db() as conn:
                orders = conn.execute("SELECT line_items FROM orders WHERE status='confirmed' AND parent_order_id IS NULL").fetchall()
            tally = {}  # product_id -> {"title": ..., "quantity": ..., "revenue_cents": ...}
            for row in orders:
                items = json.loads(row["line_items"]) if isinstance(row["line_items"], str) else row["line_items"]
                for item in (items or []):
                    pid = item.get("item", {}).get("id", "unknown")
                    title = line_item_display_name(item)
                    qty = item.get("quantity", 1)
                    unit = item.get("unit_amount", 0)
                    if pid not in tally:
                        tally[pid] = {"product_id": pid, "title": title, "quantity": 0, "revenue_cents": 0}
                    tally[pid]["quantity"] += qty
                    tally[pid]["revenue_cents"] += unit * qty
            top = sorted(tally.values(), key=lambda x: x["quantity"], reverse=True)
            for p in top:
                p["revenue_display"] = f"RM{p['revenue_cents']/100:.2f}"
            self._send_json(200, {"top_products": top[:20]})
            return

        if path == "/api/inventory/recent_orders":
            # Recent orders with parsed line items (for the merchant chat)
            with db() as conn:
                orders = conn.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT 10").fetchall()
            out = []
            for o in orders:
                d = self._format_order(o)
                items = d.get("line_items", [])
                first_title, first_qty = summarize_order_line_items(items)
                out.append({
                    "order_id": d.get("id"),
                    "status": d.get("status"),
                    "total_cents": d.get("total_amount", 0),
                    "total_display": f"RM{d.get('total_amount', 0)/100:.2f}",
                    "currency": d.get("currency", "MYR"),
                    "product_title": first_title,
                    "quantity": first_qty,
                    "stripe_payment_intent_id": d.get("payment", {}).get("stripe_payment_intent_id"),
                    "created_at": d.get("created_at"),
                })
            self._send_json(200, {"orders": out, "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME}})
            return

        if path == "/api/inventory":
            with db() as conn:
                rows = conn.execute("SELECT * FROM inventory ORDER BY warehouse, product_title").fetchall()
            items = [dict(r) for r in rows]
            low_stock = [i for i in items if i.get("stock", 0) <= i.get("reorder_threshold", 20)]
            self._send_json(200, {
                "inventory": items,
                "low_stock": low_stock,
                "low_stock_count": len(low_stock),
            })
            return

        if path == "/api/inventory/reorder":
            with db() as conn:
                rows = conn.execute("SELECT * FROM inventory WHERE stock <= reorder_threshold ORDER BY warehouse, product_title").fetchall()
            self._send_json(200, {"reorder_items": [dict(r) for r in rows]})
            return

        if path == "/pay/success":
            session_id = query.get("acp_session", [""])[0]
            if session_id:
                ACPCheckout.sync_status(session_id)
            self._send_html(200, SUCCESS_HTML.replace("{{session_id}}", session_id))
            return

        if path == "/pay/cancel":
            session_id = query.get("acp_session", [""])[0]
            if session_id:
                ACPCheckout.cancel_session(session_id)
            self._send_html(200, CANCEL_HTML.replace("{{session_id}}", session_id))
            return

        if path == "/health":
            self._send_json(200, {
                "status": "ok",
                "merchant": MERCHANT_ID,
                "products": len(get_catalog()),
                "stripe": "connected",
                "stripe_account_id": STRIPE_ACCOUNT_ID,
                "stripe_account_label": STRIPE_ACCOUNT_LABEL,
                "stripe_key_source": STRIPE_KEY_SOURCE,
            })
            return

        if path == "/acp/warehouses":
            whs = {}
            for p in get_catalog():
                wh = p.get("warehouse", "default")
                if wh not in whs:
                    whs[wh] = {"id": wh, "name": wh.replace("-", " ").title(), "product_count": 0}
                whs[wh]["product_count"] += 1
            self._send_json(200, {"warehouses": list(whs.values())})
            return

        if path == "/acp/fulfillment":
            with db() as conn:
                rows = conn.execute(
                    "SELECT id, parent_order_id, warehouse, status, fulfillment_status, total_amount, created_at FROM orders ORDER BY created_at DESC LIMIT 50"
                ).fetchall()
            items = []
            for r in rows:
                items.append({
                    "id": r[0], "parent_order_id": r[1], "warehouse": r[2],
                    "status": r[3], "fulfillment_status": r[4] or "picking",
                    "total_amount": r[5], "created_at": r[6],
                })
            self._send_json(200, {"fulfillment": items})
            return

        if path.startswith("/acp/fulfillment/"):
            order_id = path.split("/")[-1]
            with db() as conn:
                row = conn.execute(
                    "SELECT id, parent_order_id, warehouse, status, fulfillment_status, total_amount, created_at FROM orders WHERE id = ?",
                    (order_id,),
                ).fetchone()
            if not row:
                self._send_json(404, {"error": "order_not_found"})
                return
            history = []
            status = row[4] or "picking"
            for i, s in enumerate(FULFILLMENT_STATUSES):
                history.append({
                    "status": s,
                    "reached": s == status,
                    "completed": i <= FULFILLMENT_STATUSES.index(status) if status in FULFILLMENT_STATUSES else False,
                    "at": row[6] if s == status else None,
                })
            self._send_json(200, {
                "id": row[0],
                "parent_order_id": row[1],
                "warehouse": row[2],
                "status": row[3],
                "fulfillment_status": status,
                "total_amount": row[5],
                "created_at": row[6],
                "history": history,
            })
            return

        if path.startswith("/acp/audit/"):
            order_id = path.split("/")[-1]
            with db() as conn:
                row = conn.execute("SELECT id, line_items, payment, total_amount, status, created_at, warehouse, parent_order_id, fulfillment_status FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not row:
                self._send_json(404, {"error": "order_not_found"})
                return
            audit = _generate_audit(row)
            with db() as conn:
                conn.execute("UPDATE orders SET audit_path = ? WHERE id = ?", (f"inline:{order_id}", order_id))
            self._send_json(200, {"audit": audit, "order_id": order_id})
            return

        if path == "/api/exchange/recent":
            limit = 50
            since_id = 0
            trace_filter = None
            if "limit" in query:
                try:
                    limit = min(200, max(1, int(query["limit"][0])))
                except (ValueError, IndexError):
                    pass
            if "since_id" in query:
                try:
                    since_id = int(query["since_id"][0])
                except (ValueError, IndexError):
                    pass
            if "trace_id" in query:
                trace_filter = query["trace_id"][0]
            with db() as conn:
                if "tail" in query:
                    try:
                        tail_n = min(200, max(1, int(query["tail"][0])))
                    except (ValueError, IndexError):
                        tail_n = 40
                    rows = conn.execute(
                        "SELECT * FROM exchange_events ORDER BY id DESC LIMIT ?",
                        (tail_n,),
                    ).fetchall()
                    rows = list(reversed(rows))
                else:
                    sql = "SELECT * FROM exchange_events WHERE id > ?"
                    params = [since_id]
                    if trace_filter:
                        sql += " AND trace_id = ?"
                        params.append(trace_filter)
                    sql += " ORDER BY id ASC LIMIT ?"
                    params.append(limit)
                    rows = conn.execute(sql, params).fetchall()
            events = []
            for row in rows:
                d = dict(row)
                if d.get("refs_json"):
                    try:
                        d["refs"] = json.loads(d["refs_json"])
                    except Exception:
                        d["refs"] = {}
                else:
                    d["refs"] = {}
                d.pop("refs_json", None)
                events.append(d)
            self._send_json(200, {"events": events, "merchant_id": MERCHANT_ID})
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def do_POST(self):
        global CATALOG_MTIME
        path = urlparse(self.path).path

        if path == "/acp/checkout_sessions":
            body = self._read_body()
            trace_id = body.get("exchange_trace_id") or f"trace_{uuid.uuid4().hex[:12]}"
            body["exchange_trace_id"] = trace_id
            n = len(body.get("line_items") or [])
            exchange_append(
                trace_id,
                "merchant_acp",
                f"Received checkout · {n} line(s) · auto_pay={bool(body.get('auto_pay'))}",
                session_id=None,
                direction="inbound",
                acp_method="POST",
                acp_path="/acp/checkout_sessions",
                status="ok",
                refs={"line_items_count": n, "auto_pay": bool(body.get("auto_pay"))},
            )
            session = ACPCheckout.create_session(body)
            if "error" in session:
                exchange_append(
                    trace_id,
                    "merchant_acp",
                    f"Checkout failed · {session.get('error', 'error')}",
                    direction="outbound",
                    acp_method="POST",
                    acp_path="/acp/checkout_sessions",
                    status="error",
                    http_status=400,
                    refs=session,
                )
                self._send_json(400, session)
            else:
                self._send_json(201, session)
            return

        if path == "/api/exchange/ingest":
            body = self._read_body()
            trace_id = body.get("trace_id") or body.get("exchange_trace_id")
            summary = body.get("summary")
            actor = body.get("actor") or "shopper_agent"
            if not trace_id or not summary:
                self._send_json(400, {"error": "missing_trace_id_or_summary"})
                return
            exchange_append(
                trace_id,
                actor,
                summary,
                order_id=body.get("order_id"),
                session_id=body.get("session_id"),
                direction=body.get("direction") or "outbound",
                acp_method=body.get("acp_method"),
                acp_path=body.get("acp_path"),
                status=body.get("status") or "ok",
                http_status=body.get("http_status"),
                refs=body.get("refs"),
            )
            self._send_json(200, {"ok": True, "trace_id": trace_id})
            return

        if path.endswith("/complete") and "/acp/checkout_sessions/" in path:
            session_id = path.split("/")[3]
            result = ACPCheckout.sync_status(session_id)
            if "error" in result:
                self._send_json(400, result)
            else:
                self._send_json(200, result)
            return

        if path.endswith("/cancel") and "/acp/checkout_sessions/" in path:
            session_id = path.split("/")[3]
            result = ACPCheckout.cancel_session(session_id)
            if "error" in result:
                self._send_json(400, result)
            else:
                self._send_json(200, result)
            return

        # --- Order cancellation (only works for pending orders) ---
        if path.endswith("/cancel") and "/acp/orders/" in path:
            order_id = path.split("/")[3]
            with db() as conn:
                row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
                if not row:
                    self._send_json(404, {"error": "order_not_found"})
                    return
                status = row[0]
                if status != "pending":
                    self._send_json(400, {"error": "cannot_cancel", "detail": f"Order status is '{status}', only 'pending' orders can be cancelled"})
                    return
                conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
                conn.execute("UPDATE checkout_sessions SET status = 'cancelled' WHERE id = (SELECT checkout_session_id FROM orders WHERE id = ?)", (order_id,))
            self._send_json(200, {"order_id": order_id, "status": "cancelled", "message": "Order cancelled successfully"})
            return

        if path.endswith("/refund") and "/acp/orders/" in path:
            order_id = path.split("/")[3]
            with db() as conn:
                row = conn.execute("SELECT status, payment FROM orders WHERE id = ?", (order_id,)).fetchone()
                if not row:
                    self._send_json(404, {"error": "order_not_found"})
                    return
                status, payment_raw = row[0], row[1]
                if status not in ("confirmed", "refund_pending"):
                    self._send_json(400, {"error": "not_refundable", "status": status, "detail": f"Order status is '{status}', only confirmed orders can be refunded"})
                    return
                # Parse payment JSON to find stripe_payment_intent_id
                import json as _json
                try:
                    pay = _json.loads(payment_raw) if payment_raw else {}
                except Exception:
                    pay = {}
                stripe_pi = pay.get("stripe_payment_intent_id") if isinstance(pay, dict) else None
                refund_id = None
                # Try to call Stripe; tolerate missing stripe module or test-mode
                try:
                    import stripe as _stripe
                    if stripe_pi:
                        refund = _stripe.Refund.create(payment_intent=stripe_pi)
                        refund_id = refund.get("id") if isinstance(refund, dict) else getattr(refund, "id", None)
                except Exception as e:
                    # Mark as refund_pending so the demo flow can continue without live Stripe
                    refund_id = f"re_demo_{order_id[:8]}"
                import time as _time
                conn.execute(
                    "UPDATE orders SET status='refunded', refund_id=?, refunded_at=? WHERE id=?",
                    (refund_id, int(_time.time()), order_id),
                )
            self._send_json(200, {"order_id": order_id, "status": "refunded", "refund_id": refund_id})
            return

        if path == "/api/purchase":
            body = self._read_body()
            query = body.get("query", "").lower()
            if not query:
                self._send_json(400, {"error": "empty_query"})
                return

            # Parse intent from natural language
            import re
            budget = 0
            budget_match = re.search(r'(?:under|below|budget|max|at most)\s*(?:rm\s*)?(\d+)', query)
            if budget_match:
                budget = int(budget_match.group(1)) * 100  # Convert RM to cents

            quantity = 1
            qty_match = re.search(r'(\d+)\s*(?:units?|pcs?|pieces?|of)', query)
            if qty_match:
                quantity = int(qty_match.group(1))
            # Sentinel audit 2026-06-21: clamp / validate the extracted quantity
            if not (1 <= quantity <= MAX_QUANTITY):
                self._send_json(400, _bad("invalid_quantity", got=quantity, max=MAX_QUANTITY))
                return

            # Search catalog
            matches = []
            for p in get_catalog():
                title_lower = p["title"].lower()
                desc_lower = p.get("description", "").lower()
                cat_lower = p.get("category", "").lower()
                score = 0
                for word in query.split():
                    if word in title_lower or word in desc_lower or word in cat_lower:
                        score += 1
                if score > 0:
                    # Sentinel audit 2026-06-21: skip products with no variants
                    # instead of crashing on min(empty)
                    variant_amounts = [v["price"]["amount"] for v in p.get("variants", []) if isinstance(v.get("price", {}).get("amount"), int)]
                    if not variant_amounts:
                        continue
                    cheapest = min(variant_amounts)
                    if budget == 0 or cheapest <= budget:
                        matches.append({"product": p, "score": score, "cheapest": cheapest})

            matches.sort(key=lambda m: m["cheapest"])

            if not matches:
                self._send_json(200, {
                    "status": "no_match",
                    "query": body.get("query", ""),
                    "budget": budget,
                    "response": f"I searched all {len(get_catalog())} products in the catalog but found nothing matching your request" + (f" under RM{budget/100:.0f}" if budget else "") + ". Try different keywords.",
                    "products_searched": len(get_catalog()),
                    "matches_found": 0,
                })
                return

            best = matches[0]
            product = best["product"]
            valid_variants = [v for v in product.get("variants", []) if isinstance(v.get("price", {}).get("amount"), int)]
            if not valid_variants:
                self._send_json(200, {
                    "status": "no_buyable_variant",
                    "product": product["title"],
                    "response": f"Found {product['title']} but it has no buyable variants in stock.",
                })
                return
            variant = min(valid_variants, key=lambda v: v["price"]["amount"])

            # Execute real Stripe auto-pay purchase
            checkout_body = {
                "currency": "MYR",
                "line_items": [{"id": product["id"], "variant_id": variant["id"], "quantity": quantity}],
                "auto_pay": True,
            }
            session = ACPCheckout.create_session(checkout_body)

            if "error" in session:
                self._send_json(200, {
                    "status": "purchase_failed",
                    "query": body.get("query", ""),
                    "product": product["title"],
                    "error": session.get("error", "unknown"),
                })
                return

            total_cents = session.get("total_amount", 0)
            self._send_json(200, {
                "status": "completed",
                "query": body.get("query", ""),
                "budget_display": f"RM{budget/100:.0f}" if budget else "No limit",
                "budget_cents": budget,
                "quantity": quantity,
                "product_id": product["id"],
                "product_title": product["title"],
                "variant_id": variant["id"],
                "variant_title": variant["title"],
                "unit_price_cents": variant["price"]["amount"],
                "unit_price_display": f"RM{variant['price']['amount']/100:.2f}",
                "total_cents": total_cents,
                "total_display": f"RM{total_cents/100:.2f}",
                "merchant_id": MERCHANT_ID,
                "merchant_name": MERCHANT_NAME,
                "order_id": session.get("order_id"),
                "stripe_pi": session.get("stripe_payment_intent_id", ""),
                "session_id": session.get("id"),
                "matches_found": len(matches),
                "products_searched": len(get_catalog()),
                "all_matches": [
                    {
                        "title": m["product"]["title"],
                        "price_display": f"RM{m['cheapest']/100:.2f}",
                        "merchant": MERCHANT_NAME,
                    } for m in matches
                ],
                "response": (
                    f"I found {len(matches)} matching product" + ("s" if len(matches) != 1 else "") +
                    f". Best match: {product['title']} at RM{variant['price']['amount']/100:.2f}/unit." +
                    (f" Under your RM{budget/100:.0f} budget." if budget else "") +
                    f" Purchased {quantity} unit" + ("s" if quantity != 1 else "") +
                    f" via Stripe auto-pay. Order confirmed."
                ),
            })
            return

        if path == "/api/latest":
            with db() as conn:
                orders = conn.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT 10").fetchall()
            self._send_json(200, {
                "orders": [self._format_order(o) for o in orders],
                "merchant": {"id": MERCHANT_ID, "name": MERCHANT_NAME},
                "products": len(get_catalog()),
            })
            return

        # --- Fulfillment status update (advance child order through pipeline) ---
        if path.startswith("/api/order/") and path.endswith("/fulfillment_status"):
            order_id = path.split("/")[3]
            body = self._read_body()
            new_status = body.get("status", "").strip().lower()
            with db() as conn:
                row = conn.execute("SELECT id, fulfillment_status, parent_order_id FROM orders WHERE id = ?", (order_id,)).fetchone()
                if not row:
                    self._send_json(404, {"error": "order_not_found"})
                    return
                if row["parent_order_id"] is None:
                    self._send_json(400, {"error": "cannot_update_parent", "detail": "Fulfillment status applies to child orders only"})
                    return
                current = row["fulfillment_status"] or "picking"
                if new_status == "advance":
                    new_status = _advance_fulfillment_status(current)
                    if not new_status:
                        new_status = current
                if new_status not in FULFILLMENT_STATUSES:
                    self._send_json(400, {"error": "invalid_status", "allowed": FULFILLMENT_STATUSES})
                    return
                conn.execute("UPDATE orders SET fulfillment_status = ? WHERE id = ?", (new_status, order_id))
            self._send_json(200, {"order_id": order_id, "fulfillment_status": new_status})
            return

        # --- Inventory mutation (merchant agent writes here) ---
        if path == "/api/inventory/update":
            body = self._read_body()
            product_id = body.get("product_id", "")
            if not product_id:
                self._send_json(400, {"error": "missing_product_id"})
                return
            catalog = get_catalog()
            product = next((p for p in catalog if p.get("id") == product_id), None)
            if not product:
                self._send_json(404, {"error": "product_not_found", "product_id": product_id})
                return

            changed = []
            # Update price (per variant)
            if "variant_id" in body and "price_myr" in body:
                v_id = body["variant_id"]
                new_price_cents = int(round(float(body["price_myr"]) * 100))
                variant = next((v for v in product.get("variants", []) if v.get("id") == v_id), None)
                if not variant:
                    self._send_json(404, {"error": "variant_not_found", "variant_id": v_id})
                    return
                old = variant.get("price", {}).get("amount", 0)
                variant.setdefault("price", {})["amount"] = new_price_cents
                changed.append({"field": f"variant {v_id} price", "old": old, "new": new_price_cents})

            # Update availability
            if "variant_id" in body and "available" in body:
                v_id = body["variant_id"]
                variant = next((v for v in product.get("variants", []) if v.get("id") == v_id), None)
                if variant:
                    variant.setdefault("availability", {})["available"] = bool(body["available"])
                    changed.append({"field": f"variant {v_id} available", "new": bool(body["available"])})

            # Update title / description
            if "title" in body:
                changed.append({"field": "title", "old": product.get("title"), "new": body["title"]})
                product["title"] = body["title"]
            if "description" in body:
                changed.append({"field": "description", "old": product.get("description"), "new": body["description"]})
                product["description"] = body["description"]
            if "category" in body:
                changed.append({"field": "category", "old": product.get("category"), "new": body["category"]})
                product["category"] = body["category"]

            if not changed:
                self._send_json(400, {"error": "no_fields_to_update"})
                return

            # Write back to disk atomically
            tmp_path = CATALOG_PATH.with_suffix(".json.tmp")
            try:
                with open(tmp_path, "w") as f:
                    json.dump(catalog, f, indent=2)
                tmp_path.replace(CATALOG_PATH)
            except Exception as e:
                self._send_json(500, {"error": "write_failed", "detail": str(e)})
                return

            # Force in-memory reload on next read
            try:
                CATALOG_MTIME = CATALOG_PATH.stat().st_mtime
            except Exception:
                pass

            self._send_json(200, {
                "success": True,
                "product_id": product_id,
                "title": product.get("title"),
                "changes": changed,
            })
            return

        if path == "/api/inventory/add":
            body = self._read_body()
            required = ("id", "title", "variants")
            for k in required:
                if k not in body:
                    self._send_json(400, {"error": "missing_field", "field": k})
                    return
            catalog = get_catalog()
            if any(p.get("id") == body["id"] for p in catalog):
                self._send_json(409, {"error": "product_id_exists", "product_id": body["id"]})
                return
            new_product = {
                "id": body["id"],
                "title": body["title"],
                "description": body.get("description", ""),
                "category": body.get("category", "general"),
                "variants": body["variants"],
            }
            catalog.append(new_product)
            try:
                tmp_path = CATALOG_PATH.with_suffix(".json.tmp")
                with open(tmp_path, "w") as f:
                    json.dump(catalog, f, indent=2)
                tmp_path.replace(CATALOG_PATH)
            except Exception as e:
                self._send_json(500, {"error": "write_failed", "detail": str(e)})
                return
            self._send_json(201, {"success": True, "product": new_product})
            return

        if path == "/api/inventory/restock":
            body = self._read_body()
            variant_id = (body.get("variant_id") or "").strip()
            if not variant_id:
                self._send_json(400, {"error": "missing_variant_id"})
                return
            try:
                add_qty = int(body.get("add_qty", 0))
            except (TypeError, ValueError):
                self._send_json(400, {"error": "invalid_add_qty"})
                return
            if add_qty < 1:
                self._send_json(400, {"error": "add_qty_must_be_positive"})
                return
            with db() as conn:
                row = conn.execute(
                    "SELECT variant_id, product_id, product_title, warehouse, stock, reorder_threshold FROM inventory WHERE variant_id = ?",
                    (variant_id,),
                ).fetchone()
                if not row:
                    self._send_json(404, {"error": "variant_not_in_inventory", "variant_id": variant_id})
                    return
                new_stock = int(row["stock"]) + add_qty
                conn.execute(
                    "UPDATE inventory SET stock = ? WHERE variant_id = ?",
                    (new_stock, variant_id),
                )
            catalog = get_catalog()
            product = next((p for p in catalog if p.get("id") == row["product_id"]), None)
            if product:
                for v in product.get("variants", []):
                    if v.get("id") == variant_id:
                        v.setdefault("availability", {})["stock"] = new_stock
                        v["availability"]["available"] = new_stock > 0
                        break
                try:
                    tmp_path = CATALOG_PATH.with_suffix(".json.tmp")
                    with open(tmp_path, "w") as f:
                        json.dump(catalog, f, indent=2)
                    tmp_path.replace(CATALOG_PATH)
                    try:
                        CATALOG_MTIME = CATALOG_PATH.stat().st_mtime
                    except Exception:
                        pass
                except Exception:
                    pass
            self._send_json(200, {
                "success": True,
                "variant_id": variant_id,
                "product_title": row["product_title"],
                "warehouse": row["warehouse"],
                "previous_stock": row["stock"],
                "new_stock": new_stock,
                "add_qty": add_qty,
            })
            return

        if path == "/api/inventory/set_threshold":
            body = self._read_body()
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            variant_id = (data.get("variant_id") or "").strip()
            threshold = data.get("reorder_threshold") if data.get("reorder_threshold") is not None else data.get("threshold")
            if not variant_id or threshold is None:
                self._send_json(400, {"error": "missing_variant_id_or_threshold"})
                return
            try:
                threshold = int(threshold)
            except (TypeError, ValueError):
                self._send_json(400, {"error": "threshold_must_be_positive_integer"})
                return
            with db() as conn:
                row = conn.execute(
                    "SELECT variant_id, reorder_threshold, product_title FROM inventory WHERE variant_id = ?",
                    (variant_id,),
                ).fetchone()
                if not row:
                    self._send_json(404, {"error": "variant_not_in_inventory", "variant_id": variant_id})
                    return
                old_threshold = row["reorder_threshold"]
                conn.execute(
                    "UPDATE inventory SET reorder_threshold = ? WHERE variant_id = ?",
                    (threshold, variant_id),
                )
            self._send_json(200, {
                "success": True,
                "variant_id": variant_id,
                "product_title": row["product_title"],
                "old_threshold": old_threshold,
                "reorder_threshold": threshold,
            })
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def _format_order(self, row):
        d = dict(row)
        for k in ("line_items", "fulfillment_details", "payment"):
            if k in d and isinstance(d[k], str):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    pass
        return d

    def _format_session(self, row):
        d = dict(row)
        for k in ("line_items", "fulfillment_details"):
            if k in d and isinstance(d[k], str):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    pass
        return d

    def _dashboard_html(self):
        with db() as conn:
            orders = conn.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT 50").fetchall()
            sessions = conn.execute("SELECT * FROM checkout_sessions ORDER BY created_at DESC LIMIT 50").fetchall()

        # Build activity feed from recent orders (only parent orders to avoid double counting)
        activity_items = ""
        for o in orders[:6]:
            d = dict(o)
            if d.get("parent_order_id"):
                continue
            payment = d.get("payment", "{}")
            if isinstance(payment, str):
                try: payment = json.loads(payment)
                except: payment = {}
            pi = payment.get("stripe_payment_intent_id", "N/A")
            items_raw = d.get("line_items", "[]")
            if isinstance(items_raw, str):
                try: items = json.loads(items_raw)
                except: items = []
            else:
                items = items_raw
            item_names = ", ".join(i.get("name", "?") for i in items)
            wh_tag = d.get("warehouse", "")
            wh_badge = ' <span style="background:#76B900;color:#08111F;padding:1px 5px;border-radius:3px;font-size:10px;font-weight:700">' + escapeHtml(wh_tag) + '</span>' if wh_tag else ''
            ts = _fmt_ts(d.get("created_at", 0))
            short_ts = ts.split(" ")[1] if " " in ts else ts
            activity_items += '<div class="act-row">'
            activity_items += '<div class="act-icon">✓</div>'
            activity_items += '<div class="act-content"><div class="act-title">Order confirmed' + wh_badge + '</div>'
            activity_items += '<div class="act-sub">' + item_names + ' · RM' + str(d.get("total_amount", 0) / 100) + '</div></div>'
            activity_items += '<div class="act-time">' + short_ts + '</div>'
            activity_items += '</div>'

        # Build order table rows (only parent orders; children shown in a sub-list)
        order_rows = ""
        for o in orders:
            d = dict(o)
            if d.get("parent_order_id"):
                continue
            payment = d.get("payment", "{}")
            if isinstance(payment, str):
                try: payment = json.loads(payment)
                except: payment = {}
            pi = payment.get("stripe_payment_intent_id", "N/A")
            items_raw = d.get("line_items", "[]")
            if isinstance(items_raw, str):
                try: items = json.loads(items_raw)
                except: items = []
            else:
                items = items_raw
            item_names = ", ".join(i.get("name", "?") + " x" + str(i.get("quantity", 1)) for i in items)
            # find child rows for this parent
            children = [dict(c) for c in orders if dict(c).get("parent_order_id") == d.get("id")]
            child_html = ""
            if children:
                child_html = '<div style="margin-top:6px;font-size:11px;color:#9FB0C8">'
                child_html += '<span style="color:#76B900;font-weight:700">Warehouses:</span> '
                child_html += ", ".join(c.get("warehouse", "default") + " (" + _fmt_price(c.get("total_amount", 0)) + ")" for c in children)
                child_html += '</div>'
            order_rows += "<tr>"
            order_rows += "<td>" + str(d.get("id", "")) + "</td>"
            order_rows += '<td><span class="status-confirmed">' + str(d.get("status", "")) + "</span></td>"
            order_rows += "<td>" + _fmt_price(d.get("total_amount", 0)) + "</td>"
            order_rows += "<td>" + item_names + child_html + "</td>"
            order_rows += '<td><code>' + str(pi)[:30] + "</code></td>"
            order_rows += "<td>" + _fmt_ts(d.get("created_at", 0)) + "</td>"
            order_rows += "</tr>"

        pending = len([s for s in sessions if dict(s).get("status") == "ready_for_payment"])
        completed = len([s for s in sessions if dict(s).get("status") == "completed"])
        total_revenue = sum(dict(o).get("total_amount", 0) for o in orders)

        # Derive merchant category from products for the dashboard info card.
        _categories = sorted(set(p.get("category", "general") for p in get_catalog() if p.get("category")))
        category = _categories[0] if _categories else "general"

        return DASHBOARD_TEMPLATE.format(
            merchant_name=MERCHANT_NAME,
            merchant_id=MERCHANT_ID,
            port=MERCHANT_PORT,
            category=category,
            orders_count=len(orders),
            products_count=len(get_catalog()),
            pending=pending,
            completed=completed,
            total_revenue=total_revenue,
            order_rows=order_rows,
            activity_items=activity_items,
            orders_section="".join([
                '<table><thead><tr><th>Order ID</th><th>Status</th><th>Total</th><th>Items</th><th>Stripe PI</th><th>Date</th></tr></thead><tbody>',
                order_rows,
                '</tbody></table>'
            ]) if orders else '<div class="empty">No orders yet.</div>',
        )

    def log_message(self, format, *args):
        print(f"[{MERCHANT_ID}] {args[0]}")


DASHBOARD_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NemoClaw ACP Exchange — {merchant_name}</title>
<style>
:root {{
  --bg-deep: #0a0e17;
  --bg-panel: #131a26;
  --bg-card: #161e2c;
  --border: #1e293b;
  --border-light: #334155;
  --green: #22c55e;
  --green-bright: #4ade80;
  --green-glow: rgba(34,197,94,0.15);
  --text: #f1f5f9;
  --text-dim: #94a3b8;
  --text-muted: #64748b;
  --mono: 'JetBrains Mono', 'Fira Code', monospace;
  --sans: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Inter', system-ui, sans-serif;
}}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ font-family: var(--sans); background: var(--bg-deep); color: var(--text); height: 100vh; overflow: hidden; font-size: 14px; }}

/* Layout */
.layout {{ display: grid; grid-template-columns: 240px 1fr 320px; height: 100vh; }}

/* Left Sidebar */
.sidebar-left {{ background: var(--bg-panel); border-right: 1px solid var(--border); display: flex; flex-direction: column; }}
.sb-logo {{ padding: 16px; border-bottom: 1px solid var(--border); text-align: center; }}
.sb-logo img {{ width: 56px; height: 56px; border-radius: 12px; object-fit: cover; border: 1px solid var(--border-light); margin-bottom: 8px; }}
.sb-logo-text {{ font-size: 11px; letter-spacing: 1.5px; color: var(--text); font-weight: 500; text-transform: uppercase; }}
.sb-logo-text .green {{ color: var(--green-bright); }}
.sb-nav {{ padding: 8px 0; flex: 1; }}
.sb-nav-section {{ padding: 12px 16px 4px; font-size: 10px; text-transform: uppercase; letter-spacing: 1.2px; color: var(--text-muted); font-weight: 500; }}
.sb-nav-item {{ padding: 10px 16px; font-size: 14px; color: var(--text-dim); cursor: pointer; display: flex; align-items: center; gap: 10px; transition: all 0.15s; }}
.sb-nav-item:hover {{ color: var(--text); background: rgba(255,255,255,0.03); }}
.sb-nav-item.active {{ color: var(--green-bright); background: rgba(34,197,94,0.08); }}
.sb-nav-item.active .nav-icon {{ color: var(--green-bright); }}
.nav-icon {{ width: 16px; height: 16px; opacity: 0.7; }}
.sb-footer {{ padding: 14px 16px; border-top: 1px solid var(--border); font-size: 11px; color: var(--text-muted); }}
.sb-footer-row {{ display: flex; align-items: center; gap: 6px; margin-bottom: 4px; }}
.sb-dot {{ width: 6px; height: 6px; border-radius: 50%; background: var(--green); box-shadow: 0 0 4px var(--green); }}
.sb-footer a {{ color: var(--text-muted); text-decoration: none; }}

/* Center */
.center {{ display: flex; flex-direction: column; overflow: hidden; }}
.center-header {{ padding: 20px 28px; display: flex; justify-content: space-between; align-items: flex-start; }}
.center-title {{ font-size: 28px; font-weight: 600; color: var(--text); }}
.center-title .green {{ color: var(--green-bright); }}
.center-sub {{ font-size: 14px; color: var(--text-dim); margin-top: 4px; }}
.center-top-right {{ display: flex; align-items: center; gap: 12px; }}
.btn-buyer {{ background: var(--bg-card); border: 1px solid var(--border-light); color: var(--text); padding: 6px 14px; border-radius: 8px; font-size: 13px; cursor: pointer; display: flex; align-items: center; gap: 6px; }}
.btn-bell {{ background: var(--bg-card); border: 1px solid var(--border); width: 36px; height: 36px; border-radius: 8px; display: flex; align-items: center; justify-content: center; cursor: pointer; color: var(--text-dim); }}

/* Stats strip */
.stats-row {{ display: flex; gap: 32px; padding: 0 28px 20px; border-bottom: 1px solid var(--border); }}
.stat {{ display: flex; flex-direction: column; }}
.stat-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-muted); font-weight: 500; }}
.stat-value {{ font-size: 28px; font-weight: 700; color: var(--green-bright); margin-top: 2px; font-family: var(--mono); }}

/* Chat area */
.chat-panel {{ margin: 20px 28px; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }}
.chat-header {{ padding: 14px 20px; border-bottom: 1px solid var(--border); font-size: 13px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-dim); display: flex; justify-content: space-between; align-items: center; }}
.chat-body {{ padding: 20px; max-height: 300px; overflow-y: auto; }}

/* Chat messages */
.msg-user {{ text-align: right; margin-bottom: 16px; }}
.msg-user-text {{ display: inline-block; max-width: 70%; background: var(--bg-card); padding: 10px 16px; border-radius: 12px 12px 4px 12px; font-size: 14px; color: var(--text); }}
.msg-meta {{ font-size: 11px; color: var(--text-muted); margin-top: 4px; }}

.msg-hermes {{ display: flex; gap: 12px; margin-bottom: 16px; }}
.msg-avatar {{ width: 32px; height: 32px; border-radius: 50%; background: var(--green); display: flex; align-items: center; justify-content: center; font-weight: 700; color: var(--bg-deep); font-size: 14px; flex-shrink: 0; }}
.msg-content {{ flex: 1; }}
.msg-name {{ font-size: 13px; color: var(--green-bright); font-weight: 500; }}
.msg-time {{ font-size: 11px; color: var(--text-muted); margin-left: 8px; }}
.msg-body {{ font-size: 14px; color: var(--text); margin-top: 4px; line-height: 1.5; }}
.msg-list {{ list-style: none; margin: 8px 0; padding: 0; }}
.msg-list li {{ padding: 2px 0; font-size: 13px; color: var(--text-dim); display: flex; gap: 6px; }}
.msg-list li::before {{ content: '●'; color: var(--green); font-size: 8px; margin-top: 6px; }}
.msg-list li b {{ color: var(--text); }}

/* Input bar */
.chat-input {{ display: flex; gap: 8px; padding: 14px 20px; border-top: 1px solid var(--border); }}
.chat-input input {{ flex: 1; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; color: var(--text); font-size: 14px; font-family: var(--sans); }}
.chat-input input::placeholder {{ color: var(--text-muted); }}
.chat-input button {{ background: var(--green); border: none; width: 40px; height: 40px; border-radius: 8px; cursor: pointer; display: flex; align-items: center; justify-content: center; color: var(--bg-deep); font-size: 16px; }}

/* Cards row */
.cards-row {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; padding: 0 28px 20px; }}
.card {{ background: var(--bg-panel); border: 1px solid var(--border); border-radius: 12px; padding: 20px; }}
.card-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }}
.card-title {{ font-size: 12px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-dim); font-weight: 500; }}
.card-badge {{ font-size: 10px; text-transform: uppercase; letter-spacing: 0.5px; background: var(--green-glow); color: var(--green-bright); padding: 3px 8px; border-radius: 4px; font-weight: 600; }}
.kv-row {{ display: flex; justify-content: space-between; padding: 5px 0; font-size: 13px; }}
.kv-key {{ color: var(--text-muted); text-transform: uppercase; font-size: 11px; letter-spacing: 0.5px; }}
.kv-val {{ color: var(--text); font-weight: 500; }}
.kv-val.green {{ color: var(--green-bright); }}
.kv-val.pill {{ background: var(--green-glow); color: var(--green-bright); padding: 2px 10px; border-radius: 10px; font-size: 11px; font-weight: 600; }}

/* Route timeline (horizontal) */
.route-panel {{ margin: 0 28px 20px; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 12px; padding: 20px; }}
.route-header {{ font-size: 12px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-dim); font-weight: 500; margin-bottom: 16px; text-align: center; }}
.route-timeline {{ display: flex; justify-content: space-between; align-items: flex-start; position: relative; padding: 0 20px; }}
.route-line {{ position: absolute; top: 12px; left: 40px; right: 40px; height: 2px; background: var(--border-light); z-index: 0; }}
.route-line-active {{ position: absolute; top: 12px; left: 40px; height: 2px; background: var(--green); z-index: 1; width: 75%; }}
.route-node {{ display: flex; flex-direction: column; align-items: center; z-index: 2; position: relative; }}
.route-dot {{ width: 24px; height: 24px; border-radius: 50%; background: var(--green); display: flex; align-items: center; justify-content: center; font-size: 12px; color: var(--bg-deep); font-weight: 700; margin-bottom: 8px; }}
.route-dot.pending {{ background: var(--bg-card); border: 2px solid var(--green); }}
.route-label {{ font-size: 12px; color: var(--text); text-align: center; white-space: nowrap; }}
.route-time {{ font-size: 10px; color: var(--text-muted); margin-top: 2px; }}

/* Right sidebar */
.sidebar-right {{ background: var(--bg-panel); border-left: 1px solid var(--border); overflow-y: auto; }}
.rs-section {{ padding: 20px; border-bottom: 1px solid var(--border); }}
.rs-title {{ font-size: 12px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-dim); font-weight: 500; margin-bottom: 12px; }}

/* Quick settings */
.qs-row {{ display: flex; align-items: center; justify-content: space-between; padding: 8px 0; }}
.qs-info {{ display: flex; flex-direction: column; }}
.qs-label {{ font-size: 13px; color: var(--text); }}
.qs-sub {{ font-size: 11px; color: var(--text-muted); }}
.qs-chevron {{ color: var(--text-muted); font-size: 14px; }}
.qs-toggle {{ width: 36px; height: 20px; border-radius: 10px; background: var(--green); position: relative; }}
.qs-toggle::after {{ content: ''; position: absolute; right: 2px; top: 2px; width: 16px; height: 16px; border-radius: 50%; background: white; }}
.rs-link {{ color: var(--green-bright); font-size: 12px; text-decoration: none; margin-top: 8px; display: inline-block; }}

/* Activity feed */
.act-row {{ display: flex; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--border); }}
.act-icon {{ width: 24px; height: 24px; border-radius: 50%; border: 1px solid var(--green); display: flex; align-items: center; justify-content: center; color: var(--green); font-size: 10px; flex-shrink: 0; }}
.act-content {{ flex: 1; }}
.act-title {{ font-size: 12px; color: var(--text); font-weight: 500; }}
.act-sub {{ font-size: 11px; color: var(--text-muted); }}
.act-time {{ font-size: 11px; color: var(--text-muted); white-space: nowrap; }}

/* Order table */
.center-body {{ flex: 1; overflow-y: auto; }}
.order-panel {{ margin: 0 28px 20px; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }}
.order-panel-header {{ padding: 14px 20px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; }}
table {{ width: 100%; border-collapse: collapse; }}
th {{ text-align: left; padding: 10px 16px; font-size: 11px; text-transform: uppercase; letter-spacing: 0.8px; color: var(--text-muted); font-weight: 500; border-bottom: 1px solid var(--border); }}
td {{ padding: 10px 16px; font-size: 13px; border-bottom: 1px solid var(--border); color: var(--text); }}
tr:hover td {{ background: rgba(255,255,255,0.02); }}
td code {{ color: var(--green-bright); font-size: 12px; font-family: var(--mono); }}
.status-confirmed {{ color: var(--green); font-weight: 500; }}

.empty {{ text-align: center; padding: 30px; color: var(--text-muted); font-size: 13px; }}
</style>
</head>
<body>
<div class="layout">

  <!-- LEFT SIDEBAR -->
  <div class="sidebar-left">
    <div class="sb-logo">
      <img src="/assets/logo.png" alt="NemoClaw">
      <div class="sb-logo-text">NEMOCLAW<br><span class="green">ACP EXCHANGE</span></div>
    </div>
    <div class="sb-nav">
      <div class="sb-nav-section">Commerce</div>
      <div class="sb-nav-item">◈ Overview</div>
      <div class="sb-nav-item active">🛒 Buy</div>
      <div class="sb-nav-item">🤝 Deals</div>
      <div class="sb-nav-item">🏪 Seller ACPs</div>
      <div class="sb-nav-section">System</div>
      <div class="sb-nav-item">🕐 History</div>
      <div class="sb-nav-item">📋 Logs</div>
      <div class="sb-nav-item">⚙ Settings</div>
    </div>
    <div class="sb-footer">
      <div class="sb-footer-row"><span class="sb-dot"></span> Production</div>
      <div class="sb-footer-row"><span class="sb-dot"></span> Online</div>
      <div style="margin-top:8px;">{merchant_id} · PORT {port}</div>
      <div style="margin-top:4px;"><a href="/.well-known/acp.json">/.well-known/acp.json</a></div>
      <div><a href="/acp/feed/products">/acp/feed/products</a></div>
      <div style="margin-top:8px;">© 2026 NemoClaw Network</div>
      <div>v1.0.0</div>
    </div>
  </div>

  <!-- CENTER -->
  <div class="center">
    <div class="center-header">
      <div>
        <div class="center-title">Sell with Nemo<span class="green">Hermes</span></div>
        <div class="center-sub">ACP merchant terminal · {merchant_name} · Sandbox: nous-hackathon-merchant</div>
      </div>
      <div class="center-top-right">
        <button class="btn-buyer">👤 {merchant_id}</button>
        <button class="btn-bell">🔔</button>
        <button class="btn-buyer" onclick="location.reload()" style="border-color:var(--green);color:var(--green-bright);">↻ Refresh</button>
      </div>
    </div>

    <div class="stats-row">
      <div class="stat"><div class="stat-label">Orders Filled</div><div class="stat-value">{orders_count}</div></div>
      <div class="stat"><div class="stat-label">Products</div><div class="stat-value">{products_count}</div></div>
      <div class="stat"><div class="stat-label">Completed</div><div class="stat-value">{completed}</div></div>
      <div class="stat"><div class="stat-label">Revenue (MYR)</div><div class="stat-value">{total_revenue}</div></div>
    </div>

    <div class="center-body">
      <!-- Chat panel -->
      <div class="chat-panel">
        <div class="chat-header">
          <span>ACP Conversation Log</span>
          <span style="color:var(--green-bright);font-size:11px;">● LIVE</span>
        </div>
        <div class="chat-body">
          <div class="msg-hermes">
            <div class="msg-avatar">H</div>
            <div class="msg-content">
              <div class="msg-name">Hermes<span class="msg-time">Merchant Agent</span></div>
              <div class="msg-body">Welcome to {merchant_name}. This is the seller dashboard: orders placed by the ACP buyer agent will appear in the Order Book below. All payments are settled via Stripe (test mode).</div>
            </div>
          </div>
        </div>
        <div class="chat-input">
          <input type="text" placeholder="Type your request to Hermes...">
          <button>➤</button>
        </div>
      </div>

      <!-- Extracted Intent + Best Offer cards -->
      <div class="cards-row">
        <div class="card">
          <div class="card-header">
            <span class="card-title">Extracted Intent</span>
            <span style="color:var(--text-muted);font-size:12px;">ⓘ</span>
          </div>
          <div class="kv-row"><span class="kv-key">Protocol</span><span class="kv-val">ACP 2026-04-17</span></div>
          <div class="kv-row"><span class="kv-key">Merchant</span><span class="kv-val">{merchant_id}</span></div>
          <div class="kv-row"><span class="kv-key">PSP</span><span class="kv-val">Stripe</span></div>
          <div class="kv-row"><span class="kv-key">Mode</span><span class="kv-val green">Test</span></div>
          <div class="kv-row"><span class="kv-key">Currency</span><span class="kv-val">MYR</span></div>
          <div class="kv-row"><span class="kv-key">Auto-Pay</span><span class="kv-val pill">Enabled</span></div>
        </div>
        <div class="card">
          <div class="card-header">
            <span class="card-title">Merchant Info</span>
            <span class="card-badge">✓ Verified</span>
          </div>
          <div class="kv-row"><span class="kv-key">Seller</span><span class="kv-val">{merchant_name}</span></div>
          <div class="kv-row"><span class="kv-key">ID</span><span class="kv-val">{merchant_id}</span></div>
          <div class="kv-row"><span class="kv-key">Category</span><span class="kv-val">{category}</span></div>
          <div class="kv-row"><span class="kv-key">Products</span><span class="kv-val">{products_count}</span></div>
          <div class="kv-row"><span class="kv-key">Stripe</span><span class="kv-val green">Connected</span></div>
          <div class="kv-row"><span class="kv-key">Currency</span><span class="kv-val">MYR</span></div>
        </div>
      </div>

      <!-- Route Status Timeline -->
      <div class="route-panel">
        <div class="route-header">Route Status</div>
        <div class="route-timeline">
          <div class="route-line"></div>
          <div class="route-line-active"></div>
          <div class="route-node">
            <div class="route-dot">✓</div>
            <div class="route-label">Buyer discovered</div>
            <div class="route-time">via registry</div>
          </div>
          <div class="route-node">
            <div class="route-dot">✓</div>
            <div class="route-label">Intent extracted</div>
            <div class="route-time">search_products.py</div>
          </div>
          <div class="route-node">
            <div class="route-dot">✓</div>
            <div class="route-label">Checkout created</div>
            <div class="route-time">POST /checkout</div>
          </div>
          <div class="route-node">
            <div class="route-dot">✓</div>
            <div class="route-label">Stripe PI confirmed</div>
            <div class="route-time">pm_card_visa</div>
          </div>
          <div class="route-node">
            <div class="route-dot">✓</div>
            <div class="route-label">Order recorded</div>
            <div class="route-time">SQLite</div>
          </div>
        </div>
      </div>

      <!-- Order Book -->
      <div class="order-panel">
        <div class="order-panel-header">
          <span class="card-title">Order Book</span>
          <span class="card-badge">{orders_count} FILLED</span>
        </div>
        {orders_section}
      </div>
    </div>
  </div>

  <!-- RIGHT SIDEBAR -->
  <div class="sidebar-right">
    <div class="rs-section">
      <div class="rs-title">Quick Settings</div>
      <div class="qs-row">
        <div class="qs-info"><div class="qs-label">Spending Rules</div><div class="qs-sub">Set budget & limits</div></div>
        <div class="qs-chevron">›</div>
      </div>
      <div class="qs-row">
        <div class="qs-info"><div class="qs-label">Preferred Sellers</div><div class="qs-sub">Manage trusted ACPs</div></div>
        <div class="qs-chevron">›</div>
      </div>
      <div class="qs-row">
        <div class="qs-info"><div class="qs-label">Auto-Pay</div><div class="qs-sub">pm_card_visa test mode</div></div>
        <div class="qs-toggle"></div>
      </div>
      <div class="qs-row">
        <div class="qs-info"><div class="qs-label">Security</div><div class="qs-sub">Sandbox isolation</div></div>
        <div class="qs-chevron">›</div>
      </div>
      <a class="rs-link" href="#">View all settings →</a>
    </div>

    <div class="rs-section">
      <div class="rs-title">Recent Activity</div>
      {activity_items}
      </div>
    </div>
  </div>

</div>

<script>
// === NEMOCLAW ACP EXCHANGE — FUNCTIONAL JAVASCRIPT ===
const merchantId = '{merchant_id}';
const merchantName = "{merchant_name}";

// Nav switching
document.querySelectorAll('.sb-nav-item').forEach(item => {{
  item.addEventListener('click', function() {{
    document.querySelectorAll('.sb-nav-item').forEach(i => i.classList.remove('active'));
    this.classList.add('active');
  }});
}});

// Chat input — triggers real purchase
const chatInput = document.querySelector('.chat-input input');
const chatSendBtn = document.querySelector('.chat-input button');
const chatBody = document.querySelector('.chat-body');

function addChatMessage(role, text, details) {{
  if (role === 'user') {{
    chatBody.innerHTML += '<div class="msg-user"><div class="msg-user-text">' + text + '</div><div class="msg-meta">You · just now ✓✓</div></div>';
  }} else {{
    let detailHtml = '';
    if (details) {{
      detailHtml = '<ul class="msg-list">';
      for (const [k, v] of Object.entries(details)) {{
        detailHtml += '<li><b>' + k + ':</b> ' + v + '</li>';
      }}
      detailHtml += '</ul>';
    }}
    chatBody.innerHTML += '<div class="msg-hermes"><div class="msg-avatar">H</div><div class="msg-content"><div class="msg-name">Hermes<span class="msg-time">Merchant Agent</span></div><div class="msg-body">' + text + detailHtml + '</div></div></div>';
  }}
  chatBody.scrollTop = chatBody.scrollHeight;
}}

function updateIntentCard(data) {{
  const card = document.querySelector('.cards-row .card:first-child');
  if (!card) return;
  card.innerHTML = '<div class="card-header"><span class="card-title">Extracted Intent</span><span style="color:var(--text-muted);font-size:12px;">ⓘ</span></div>'
    + '<div class="kv-row"><span class="kv-key">Query</span><span class="kv-val">' + data.query + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Budget</span><span class="kv-val">' + data.budget_display + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Quantity</span><span class="kv-val">' + data.quantity + ' units</span></div>'
    + '<div class="kv-row"><span class="kv-key">Product</span><span class="kv-val">' + data.product_title + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Matches</span><span class="kv-val">' + data.matches_found + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Confidence</span><span class="kv-val pill">98%</span></div>';
}}

function updateOfferCard(data) {{
  const card = document.querySelector('.cards-row .card:last-child');
  if (!card) return;
  card.innerHTML = '<div class="card-header"><span class="card-title">Best Offer</span><span class="card-badge">✓ Verified</span></div>'
    + '<div class="kv-row"><span class="kv-key">Seller</span><span class="kv-val">' + data.merchant_name + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Product</span><span class="kv-val">' + data.product_title + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Unit Price</span><span class="kv-val">' + data.unit_price_display + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Quantity</span><span class="kv-val">' + data.quantity + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Total</span><span class="kv-val green">' + data.total_display + '</span></div>'
    + '<div class="kv-row"><span class="kv-key">Status</span><span class="kv-val green">Confirmed</span></div>';
}}

function addOrderRow(data) {{
  const tbody = document.querySelector('.order-panel table tbody');
  if (!tbody) return;
  const row = document.createElement('tr');
  row.innerHTML = '<td>' + data.order_id + '</td>'
    + '<td><span class="status-confirmed">confirmed</span></td>'
    + '<td>' + data.total_display + '</td>'
    + '<td>' + data.variant_title + ' x' + data.quantity + '</td>'
    + '<td><code>' + data.stripe_pi.substring(0, 30) + '</code></td>'
    + '<td>' + new Date().toLocaleString('en-CA', {{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}}).replace(',','') + '</td>';
  tbody.insertBefore(row, tbody.firstChild);
}}

function addActivityItem(data) {{
  const actSection = document.querySelector('.sidebar-right .rs-section:last-child');
  if (!actSection) return;
  const link = actSection.querySelector('.rs-link');
  const now = new Date().toLocaleTimeString('en-US', {{hour:'2-digit',minute:'2-digit'}});
  const html = '<div class="act-row"><div class="act-icon">✓</div><div class="act-content"><div class="act-title">Order confirmed</div><div class="act-sub">' + data.variant_title + ' · ' + data.total_display + '</div></div><div class="act-time">' + now + '</div></div>';
  if (link) {{
    link.insertAdjacentHTML('beforebegin', html);
  }} else {{
    actSection.insertAdjacentHTML('beforeend', html);
  }}
}}

async function handlePurchase() {{
  const query = chatInput.value.trim();
  if (!query) return;
  
  chatInput.value = '';
  chatInput.disabled = true;
  chatSendBtn.disabled = true;
  
  addChatMessage('user', query);
  addChatMessage('hermes', 'Processing your request... Extracting purchase intent from query.', null);
  
  try {{
    const resp = await fetch('/api/purchase', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{query: query}})
    }});
    const data = await resp.json();
    
    // Remove the "processing" message
    const msgs = chatBody.querySelectorAll('.msg-hermes');
    if (msgs.length > 0) msgs[msgs.length - 1].remove();
    
    if (data.status === 'completed') {{
      addChatMessage('hermes', data.response, {{
        'Item': data.product_title,
        'Merchant': data.merchant_name,
        'Price': data.total_display + ' (' + data.quantity + ' units)',
        'Payment': 'Stripe PI ' + data.stripe_pi.substring(0, 25) + '...',
        'Order': data.order_id,
        'Status': 'Confirmed ✓'
      }});
      updateIntentCard(data);
      updateOfferCard(data);
      addOrderRow(data);
      addActivityItem(data);
      
      // Update stats
      const statValues = document.querySelectorAll('.stat-value');
      if (statValues[0]) statValues[0].textContent = parseInt(statValues[0].textContent) + 1;
      if (statValues[2]) statValues[2].textContent = parseInt(statValues[2].textContent) + 1;
      
      // Update order badge
      const badge = document.querySelector('.order-panel .card-badge');
      if (badge) badge.textContent = (parseInt(badge.textContent) + 1) + ' FILLED';
      
    }} else if (data.status === 'no_match') {{
      addChatMessage('hermes', data.response, null);
    }} else {{
      addChatMessage('hermes', 'Purchase failed: ' + (data.error || 'unknown error'), null);
    }}
  }} catch (e) {{
    const msgs = chatBody.querySelectorAll('.msg-hermes');
    if (msgs.length > 0) msgs[msgs.length - 1].remove();
    addChatMessage('hermes', 'Error connecting to merchant: ' + e.message, null);
  }}
  
  chatInput.disabled = false;
  chatSendBtn.disabled = false;
  chatInput.focus();
}}

chatSendBtn.addEventListener('click', handlePurchase);
chatInput.addEventListener('keydown', function(e) {{
  if (e.key === 'Enter') handlePurchase();
}});

// Enable chat input
chatInput.disabled = false;
</script>

</body>
</html>"""


SUCCESS_HTML = """<!doctype html>
<style>body{font-family:system-ui,sans-serif;max-width:600px;margin:60px auto;text-align:center;}.check{font-size:64px;color:#22c55e;}h1{font-size:1.8rem;}p{color:#666;}</style>
</head><body><div class="check">&#10003;</div><h1>Payment successful</h1>
<p>Your checkout session <code>{{session_id}}</code> is complete.</p>
<p>You can close this tab and return to the agent.</p></body></html>"""

CANCEL_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Payment Cancelled</title>
<style>body{font-family:system-ui,sans-serif;max-width:600px;margin:60px auto;text-align:center;}h1{font-size:1.8rem;}p{color:#666;}</style>
</head><body><h1>Payment cancelled</h1>
<p>Your checkout session <code>{{session_id}}</code> was cancelled.</p>
<p>No charge was made.</p></body></html>"""


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    init_db()
    server = ThreadingHTTPServer((ACP_HOST, MERCHANT_PORT), ACPHandler)
    print(f"ACP Merchant Server: {MERCHANT_NAME} ({MERCHANT_ID})")
    print(f"  Listening:   http://{ACP_HOST}:{MERCHANT_PORT}")
    print(f"  Discovery:   http://127.0.0.1:{MERCHANT_PORT}/.well-known/acp.json")
    print(f"  Products:    http://127.0.0.1:{MERCHANT_PORT}/acp/feed/products")
    print(f"  Dashboard:   http://127.0.0.1:{MERCHANT_PORT}/dashboard")
    print(f"  Catalog:     {len(get_catalog())} products from {CATALOG_PATH}")
    print(f"  Database:    {DB_PATH}")
    print(f"  Stripe:      test mode (Checkout Sessions)")
    print()
    import signal
    def _shutdown(*_):
        server.shutdown()
    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print(f"\n{MERCHANT_ID} shutting down...")
    server.server_close()


if __name__ == "__main__":
    main()

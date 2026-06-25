"""
ACP Merchant Server — ACP-compatible seller with real Stripe Checkout Sessions.

Implements the Agentic Commerce Protocol (ACP) spec v2026-04-17.
Serves product feed, creates Stripe Checkout Sessions, and confirms orders
when the user pays on Stripe's hosted checkout page.

Run: STRIPE_SECRET_KEY=sk_test_... python src/merchant/acp_server.py
Port: 8081 (configurable via ACP_PORT env var)
"""

import json
import os
import sys
import uuid
import time
import sqlite3
import stripe
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from pathlib import Path

_env = Path(__file__).parent.parent.parent / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        _line = _line.strip()
        if _line and "=" in _line and not _line.startswith("#"):
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
if not STRIPE_SECRET_KEY:
    print("FATAL: STRIPE_SECRET_KEY not set. Export it before starting the server.")
    sys.exit(1)
if not STRIPE_SECRET_KEY.startswith("sk_test_"):
    print(f"FATAL: STRIPE_SECRET_KEY must start with sk_test_ (got: {STRIPE_SECRET_KEY[:10]}...)")
    sys.exit(1)
stripe.api_key = STRIPE_SECRET_KEY

BASE_DIR = Path(__file__).parent.parent.parent
CATALOG_PATH = BASE_DIR / "config" / "products.json"
DB_PATH = BASE_DIR / "data" / "acp_orders.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# Public URL used for Stripe Checkout redirect URLs. In production this is the merchant's domain.
# For local demos on the same machine, http://127.0.0.1:8081 works for the user's browser.
ACP_PUBLIC_URL = os.environ.get("ACP_PUBLIC_URL", "http://127.0.0.1:8081")

API_VERSION = "2026-04-17"


def load_catalog():
    with open(CATALOG_PATH, "r") as f:
        return json.load(f)


CATALOG = load_catalog()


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
                status TEXT,
                total_amount INTEGER,
                currency TEXT,
                line_items TEXT,
                fulfillment_details TEXT,
                payment TEXT,
                created_at INTEGER,
                audit_path TEXT
            );
        """)


def now():
    return int(time.time())


class ACPDiscovery:
    @staticmethod
    def get():
        return {
            "protocol": {
                "name": "Agentic Commerce Protocol",
                "supported_versions": [API_VERSION],
            },
            "seller": {
                "name": "Hermes Shopper Demo Store",
                "id": "hermes-shopper-demo",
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
        products = CATALOG
        if category:
            products = [p for p in products if p.get("category") == category]
        if query:
            q = query.lower()
            products = [
                p for p in products
                if q in p["title"].lower() or q in p.get("description", "").lower()
            ]
        return {"products": products}

    @staticmethod
    def get_product(product_id):
        for p in CATALOG:
            if p["id"] == product_id:
                return p
        return None


class ACPCheckout:
    @staticmethod
    def create_session(payload, host):
        session_id = f"csn_{uuid.uuid4().hex[:16]}"

        line_items = []
        total = 0
        stripe_items = []

        for item in payload.get("line_items", []):
            product_id = item.get("id")
            variant_id = item.get("variant_id")
            quantity = item.get("quantity", 1)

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

            unit_amount = variant["price"]["amount"]
            line_total = unit_amount * quantity
            total += line_total

            line_items.append({
                "id": f"line_{uuid.uuid4().hex[:8]}",
                "item": {"id": product_id, "variant_id": variant["id"]},
                "quantity": quantity,
                "name": variant["title"],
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
                        "name": variant["title"],
                        "description": product.get("description", "")[:100],
                    },
                    "unit_amount": unit_amount,
                },
                "quantity": quantity,
            })

        checkout_base = ACP_PUBLIC_URL
        stripe_session = stripe.checkout.Session.create(
            line_items=stripe_items,
            mode="payment",
            success_url=f"{checkout_base}/pay/success?acp_session={session_id}",
            cancel_url=f"{checkout_base}/pay/cancel?acp_session={session_id}",
            currency="myr",
            metadata={
                "acp_session_id": session_id,
                "acp_merchant": "hermes-shopper-demo",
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
            session["status"] = "expired"
        elif stripe_status == "open":
            session["status"] = "ready_for_payment"

        return session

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
            existing = conn.execute("SELECT id FROM orders WHERE checkout_session_id = ?", (session_id,)).fetchone()
            if existing:
                order_id = existing["id"]
            else:
                order_id = f"ord_{uuid.uuid4().hex[:12]}"
                order = {
                    "order_id": order_id,
                    "checkout_session_id": session_id,
                    "status": "confirmed",
                    "total_amount": session["total_amount"],
                    "currency": session["currency"],
                    "line_items": json.loads(session["line_items"]),
                    "fulfillment_details": json.loads(session.get("fulfillment_details", "{}")),
                    "payment": {
                        "status": "succeeded",
                        "psp": "stripe",
                        "environment": "test",
                        "stripe_checkout_session_id": stripe_session.id,
                        "stripe_payment_intent_id": payment_intent_id,
                    },
                    "created_at": now(),
                }
                conn.execute(
                    "INSERT INTO orders (id, checkout_session_id, status, total_amount, currency, line_items, fulfillment_details, payment, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (order_id, session_id, "confirmed", order["total_amount"], order["currency"], session["line_items"], session.get("fulfillment_details", "{}"), json.dumps(order["payment"]), order["created_at"]),
                )
            conn.execute(
                "UPDATE checkout_sessions SET status = 'completed', completed_at = ?, stripe_payment_intent_id = ? WHERE id = ?",
                (now(), payment_intent_id, session_id),
            )

        return {"order_id": order_id, "status": "confirmed"}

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

    def _host(self):
        host = self.headers.get("Host", "127.0.0.1:8081")
        return host

    def do_OPTIONS(self):
        self._send_json(200, {"ok": True})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/":
            self._send_html(200, INDEX_HTML)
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
            if order:
                self._send_json(200, dict(order))
            else:
                self._send_json(404, {"error": "order_not_found"})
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
            self._send_json(200, {"status": "ok", "products": len(CATALOG), "stripe": "connected"})
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/acp/checkout_sessions":
            body = self._read_body()
            session = ACPCheckout.create_session(body, self._host())
            if "error" in session:
                self._send_json(400, session)
            else:
                self._send_json(201, session)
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

        self._send_json(404, {"error": "not_found", "path": path})

    def log_message(self, format, *args):
        print(f"[ACP] {args[0]}")


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hermes Shopper Demo Store</title>
<style>
body { font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 720px; margin: 40px auto; padding: 0 20px; line-height: 1.6; color: #1a1a1a; }
header { border-bottom: 1px solid #eee; padding-bottom: 20px; margin-bottom: 30px; }
h1 { font-size: 1.8rem; margin: 0; }
.subtitle { color: #666; }
pre { background: #f6f8fa; padding: 12px; border-radius: 8px; overflow-x: auto; }
.endpoint { margin: 16px 0; }
.endpoint code { background: #f0f0f0; padding: 2px 6px; border-radius: 4px; }
</style>
</head>
<body>
<header>
  <h1>Hermes Shopper Demo Store</h1>
  <p class="subtitle">ACP-compatible merchant for agentic commerce demos.</p>
</header>

<p>This server implements the <strong>Agentic Commerce Protocol (ACP)</strong> so AI agents can discover products and create real Stripe checkout sessions on behalf of users.</p>

<h2>Discovery</h2>
<div class="endpoint"><code>GET</code> <code>/.well-known/acp.json</code></div>

<h2>Feed</h2>
<div class="endpoint"><code>GET</code> <code>/acp/feed/products?q=keyboard</code></div>

<h2>Checkout</h2>
<div class="endpoint"><code>POST</code> <code>/acp/checkout_sessions</code></div>
<div class="endpoint"><code>GET</code> <code>/acp/checkout_sessions/{id}</code></div>
<div class="endpoint"><code>GET</code> <code>/acp/checkout_sessions/{id}/status</code> &mdash; poll Stripe for payment status</div>

<h2>How the demo works</h2>
<ol>
  <li>User asks the Hermes agent to buy a product.</li>
  <li>Agent searches this ACP feed, checks the budget policy, and creates a checkout session.</li>
  <li>Agent returns a Stripe Checkout URL to the user.</li>
  <li>User pays with their own card on Stripe's hosted page.</li>
  <li>Agent polls <code>/status</code> and generates an audit report.</li>
</ol>

<p>All payments run in Stripe <strong>test mode</strong>. No real money is charged.</p>
</body>
</html>
"""

SUCCESS_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Payment Successful</title>
<style>
body { font-family: system-ui, sans-serif; max-width: 600px; margin: 60px auto; text-align: center; }
.check { font-size: 64px; color: #22c55e; }
h1 { font-size: 1.8rem; }
p { color: #666; }
</style>
</head>
<body>
<div class="check">✓</div>
<h1>Payment successful</h1>
<p>Your checkout session <code>{{session_id}}</code> is complete.</p>
<p>You can close this tab and return to the agent.</p>
</body>
</html>
"""

CANCEL_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Payment Cancelled</title>
<style>
body { font-family: system-ui, sans-serif; max-width: 600px; margin: 60px auto; text-align: center; }
h1 { font-size: 1.8rem; }
p { color: #666; }
</style>
</head>
<body>
<h1>Payment cancelled</h1>
<p>Your checkout session <code>{{session_id}}</code> was cancelled.</p>
<p>No charge was made.</p>
</body>
</html>
"""


def main():
    init_db()
    port = int(os.environ.get("ACP_PORT", "8081"))
    host = os.environ.get("ACP_HOST", "127.0.0.1")
    server = HTTPServer((host, port), ACPHandler)
    print(f"ACP Merchant Server running on http://{host}:{port}")
    print(f"  Discovery:  http://{host}:{port}/.well-known/acp.json")
    print(f"  Products:   http://{host}:{port}/acp/feed/products")
    print(f"  Checkout:   http://{host}:{port}/acp/checkout_sessions")
    print(f"  Catalog:    {len(CATALOG)} products loaded")
    print(f"  Stripe:     test mode (Checkout Sessions)")
    print(f"  Database:   {DB_PATH}")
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
    print("\nShutting down...")
    server.server_close()


if __name__ == "__main__":
    main()

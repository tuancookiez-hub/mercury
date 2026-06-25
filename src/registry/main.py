"""
Merchant Registry — lightweight host service that tracks ACP merchants.

Run: python src/registry/main.py
Port: 8090 (configurable via REGISTRY_PORT env var)
"""

import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

REGISTRY_PORT = int(os.environ.get("REGISTRY_PORT", "8090"))
REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "0.0.0.0")
MERCHANTS = {}


def load_merchants():
    """Seed registry with default merchants for the hackathon demo.

    ACP URLs use 127.0.0.1 so they work from the host.
    Inside a NemoClaw sandbox, the buyer scripts should set REGISTRY_HOST=host.docker.internal
    and the registry should be re-seeded with host.docker.internal URLs.
    """
    # Auto-detect: if REGISTRY_HOST is host.docker.internal, use that for ACP URLs too
    host = os.environ.get("MERCHANT_HOST", "127.0.0.1")
    register({
        "id": "bobs-pc-parts",
        "name": "Bob's Fresh Market",
        "category": "grocery",
        "acp_url": f"http://{host}:8081",
        "warehouses": ["fresh-produce", "frozen-foods", "pantry-dry-goods"],
        "status": "online",
    })


def register(merchant):
    MERCHANTS[merchant["id"]] = merchant
    return merchant


class RegistryHandler(BaseHTTPRequestHandler):
    def _send_json(self, code, data):
        body = json.dumps(data, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # CORS: wildcard is fine for a localhost-only dev service.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"error": "invalid_json"})
            return None

    def do_OPTIONS(self):
        self._send_json(200, {"ok": True})

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/merchants":
            self._send_json(200, {"merchants": list(MERCHANTS.values())})
            return

        if path.startswith("/merchants/"):
            merchant_id = path.split("/")[-1]
            merchant = MERCHANTS.get(merchant_id)
            if merchant:
                self._send_json(200, merchant)
            else:
                self._send_json(404, {"error": "merchant_not_found", "id": merchant_id})
            return

        if path == "/health":
            self._send_json(200, {"status": "ok", "merchants": len(MERCHANTS)})
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/merchants":
            body = self._read_body()
            if body is None:
                return
            if not body.get("id") or not body.get("acp_url"):
                self._send_json(400, {"error": "missing_id_or_acp_url"})
                return
            if body.get("id") in MERCHANTS:
                self._send_json(409, {"error": "merchant_id_exists", "id": body.get("id")})
                return
            merchant = register(body)
            self._send_json(201, merchant)
            return

        self._send_json(404, {"error": "not_found", "path": path})


if __name__ == "__main__":
    load_merchants()
    server = HTTPServer((REGISTRY_HOST, REGISTRY_PORT), RegistryHandler)
    print(f"Merchant registry running on http://0.0.0.0:{REGISTRY_PORT}")
    print(f"Registered merchants: {list(MERCHANTS.keys())}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nRegistry shutting down")

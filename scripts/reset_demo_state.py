#!/usr/bin/env python3
"""Reset Mercury demo state: buyer sessions, in-memory orders, ACP orders + exchange trace.

Usage (from repo root):
  python scripts/reset_demo_state.py
  python scripts/reset_demo_state.py --restart   # also restart :8095/:8096 buyer+merchant UI

Does NOT reset catalog, inventory stock, or Stripe keys.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUYER_DB = ROOT / ".tmp" / "buyer_chat.db"
MERCHANT_CHAT_DB = ROOT / "src" / "hermes-skills" / "merchant" / ".tmp" / "merchant_chat.db"
HOST_ACP_DB = ROOT / "data" / "acp_orders_bobs-pc-parts.db"


def _http(method: str, url: str, body: dict | None = None) -> tuple[int, str]:
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")
    except Exception as e:
        return 0, str(e)


def _merchant_container() -> str | None:
    r = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}", "--filter", "name=openshell-nous-hackathon-merchant"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    names = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    return names[0] if names else None


def _clear_sqlite(path: Path, tables: list[str]) -> None:
    if not path.exists():
        print(f"  skip (no file): {path}")
        return
    conn = sqlite3.connect(str(path))
    for t in tables:
        try:
            conn.execute(f"DELETE FROM {t}")
        except sqlite3.OperationalError as e:
            print(f"  warn {path.name} {t}: {e}")
    conn.commit()
    conn.close()
    print(f"  cleared {tables} in {path}")


def _clear_acp_in_container(container: str) -> None:
    py = r"""
import sqlite3
for path in (
    "/sandbox/project/data/acp_orders_bobs-pc-parts.db",
    "/sandbox/project/data/acp_orders_alices-office-supplies.db",
):
    try:
        c = sqlite3.connect(path)
        c.execute("DELETE FROM exchange_events")
        c.execute("DELETE FROM orders")
        c.commit()
        c.close()
        print("cleared", path)
    except Exception as e:
        print("skip", path, e)
"""
    r = subprocess.run(
        ["docker", "exec", container, "python3", "-c", py],
        capture_output=True,
        text=True,
        timeout=30,
    )
    print(r.stdout.strip() or "(no stdout)")
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
        raise SystemExit(f"container ACP clear failed (code {r.returncode})")


def _restart_dashboards() -> None:
    ps1 = ROOT / "scripts" / "start_demo.ps1"
    if not ps1.exists():
        print("  start_demo.ps1 missing — restart buyer/merchant manually")
        return
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
        cwd=str(ROOT),
        timeout=120,
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Reset Mercury hackathon demo state")
    ap.add_argument("--restart", action="store_true", help="Run start_demo.ps1 after reset")
    ap.add_argument("--no-docker", action="store_true", help="Only clear host DBs + buyer API")
    args = ap.parse_args()

    print("=== Mercury demo reset ===")

    print("[1] Buyer sessions + in-memory order history (API)")
    code, body = _http("POST", "http://127.0.0.1:8095/api/sessions/clear", {})
    print(f"  POST /api/sessions/clear -> {code} {body[:120]}")
    if code == 0:
        print("  buyer not reachable — will clear SQLite on disk")

    print("[2] Buyer SQLite (host)")
    _clear_sqlite(BUYER_DB, ["chat_messages", "chat_sessions"])

    print("[3] Merchant owner chat SQLite (host)")
    _clear_sqlite(MERCHANT_CHAT_DB, ["chat_messages", "chat_sessions"])

    print("[4] ACP orders + exchange trace")
    if args.no_docker:
        _clear_sqlite(HOST_ACP_DB, ["exchange_events", "orders"])
    else:
        ctn = _merchant_container()
        if not ctn:
            print("  no merchant container — clearing host copy only")
            _clear_sqlite(HOST_ACP_DB, ["exchange_events", "orders"])
        else:
            print(f"  container: {ctn}")
            _clear_acp_in_container(ctn)
            _clear_sqlite(HOST_ACP_DB, ["exchange_events", "orders"])

    print("[5] Verify counts")
    code, body = _http("GET", "http://127.0.0.1:8081/api/exchange/recent?tail=5", None)
    if code == 200:
        try:
            n = len(json.loads(body).get("events") or [])
            print(f"  exchange tail events: {n}")
        except Exception:
            pass
    code, body = _http("GET", "http://127.0.0.1:8095/api/orders", None)
    if code == 200:
        try:
            n = len(json.loads(body).get("orders") or [])
            print(f"  buyer /api/orders: {n}")
        except Exception:
            pass
    code, body = _http("GET", "http://127.0.0.1:8095/api/sessions", None)
    if code == 200:
        try:
            n = len(json.loads(body).get("sessions") or [])
            print(f"  buyer sessions: {n}")
        except Exception:
            pass

    if args.restart:
        print("[6] Restart dashboards (start_demo.ps1)")
        _restart_dashboards()

    print("")
    print("Done. Hard-refresh buyer (:8095), theater (:8097), merchant (:8096).")
    print("Merchant audit log is in-memory — restart merchant dashboard if Overview still shows old audit counts.")


if __name__ == "__main__":
    main()
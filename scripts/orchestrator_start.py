#!/usr/bin/env python3
"""
Nous Hackathon startup orchestrator — Windows host-side.

Starts everything from a fresh reboot:
  1. Merchant sandbox: registry + Nous Market ACP + merchant agent bridge
  2. Buyer dashboard on port 8095
  3. Merchant dashboard on port 8096

Run:
    python scripts/orchestrator_start.py

Requirements:
    - Docker Desktop + WSL2 backend running
    - Merchant container named openshell-nous-hackathon-merchant-*
    - Buyer container named openshell-nous-hackathon-hermes-*
    - .tmp/nous_api_key.txt must exist for buyer LLM calls
"""

import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp"


def run(cmd, timeout=30, check=False, quiet=False):
    """Run a shell command; return (rc, stdout, stderr)."""
    if not quiet:
        print(f"  $ {cmd}")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=True)
    if r.returncode != 0 and not quiet:
        print(f"  rc={r.returncode} stdout={r.stdout[:300]} stderr={r.stderr[:300]}")
    if check and r.returncode != 0:
        raise RuntimeError(f"Command failed (rc={r.returncode}): {r.stderr[:300]}")
    return r.returncode, r.stdout, r.stderr


def get_container(name_prefix):
    """Find running container by prefix; returns name or None."""
    rc, out, _ = run(f'docker ps --format "{{{{.Names}}}}" --filter name={name_prefix}', quiet=True)
    if rc != 0:
        return None
    for line in out.splitlines():
        if line.strip():
            return line.strip()
    return None


def wait_for_url(url, name, timeout=120, interval=3):
    """Poll URL until healthy or timeout."""
    deadline = time.time() + timeout
    last_error = None
    attempts = 0
    while time.time() < deadline:
        attempts += 1
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                r.read()
                print(f"  [ok] {name} at {url} ({attempts} attempts)")
                return True
        except Exception as e:
            last_error = str(e)
            time.sleep(interval)
    print(f"  [!!] {name} did not become ready after {timeout}s: {last_error}")
    return False


def free_port(port):
    """Kill any process listening on a Windows port via PowerShell."""
    rc, _, _ = run(
        f'powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort {port} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess | Sort-Object -Unique | ForEach-Object {{ Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }}"',
        quiet=True,
    )
    return rc == 0


def start_merchant(merchant):
    """Start all services inside the merchant sandbox."""
    print(f"\n[merchant] {merchant}")

    # Copy the latest startup script into the container
    run(f'docker cp "{ROOT}/scripts/start_merchant_sandbox_servers.sh" {merchant}:/sandbox/project/scripts/start_merchant_sandbox_servers.sh')

    # Copy latest code into merchant sandbox so it's always current
    for src in ["src/hermes-skills/merchant", "src/hermes-skills/merchants", "src/registry", "config"]:
        run(f'docker cp "{ROOT}/{src}" {merchant}:/sandbox/project/{Path(src).parent}/')

    # Stop any stale services inside the merchant container without killing our own shell.
    kill_script = (
        'for pat in src/registry/main.py src/hermes-skills/merchant/scripts/acp_server.py '
        'src/hermes-skills/merchant/scripts/merchant_agent_bridge.py; do '
        '  for p in $(pgrep -f "$pat" 2>/dev/null); do '
        '    if [ "$p" != "$$" ]; then kill -9 "$p" 2>/dev/null || true; fi; '
        '  done; '
        'done; '
        'sleep 3'
    )
    run(f'docker exec {merchant} bash -c "{kill_script}"', timeout=30)

    # Start services via docker exec -d so the script stays alive in the container
    run(f'docker exec -d {merchant} bash /sandbox/project/scripts/start_merchant_sandbox_servers.sh')

    print("  [..] waiting for merchant services")
    if not wait_for_url("http://127.0.0.1:8090/merchants", "registry", timeout=60):
        return False
    if not wait_for_url("http://127.0.0.1:8081/health", "merchant acp", timeout=60):
        return False
    return True


def start_buyer(merchant_name, buyer):
    """Start buyer dashboard on host."""
    print(f"\n[buyer-dashboard]")
    free_port(8095)

    # Copy latest code into buyer sandbox
    for src in ["src/hermes-skills/shopper", "src/hermes-skills/merchant", "src/registry", "config"]:
        run(f'docker cp "{ROOT}/{src}" {buyer}:/sandbox/project/{Path(src).parent}/')

    # Copy Nous API key into buyer container
    key_path = TMP / "nous_api_key.txt"
    if key_path.exists():
        run(f'docker cp "{key_path}" {buyer}:/tmp/nous_token.txt')
    else:
        print(f"  [!!] missing {key_path}; buyer LLM may fail")

    # Start buyer dashboard as a background process on host
    env = os.environ.copy()
    env["REGISTRY_HOST"] = "127.0.0.1"
    p = subprocess.Popen(
        [sys.executable, "src/hermes-skills/shopper/scripts/buyer_dashboard.py"],
        cwd=ROOT,
        env=env,
        creationflags=0x00000008,
    )
    print(f"  started pid={p.pid}")
    return wait_for_url("http://127.0.0.1:8095/api/status", "buyer dashboard", timeout=60)


def start_merchant_dashboard():
    """Start merchant dashboard on host."""
    print(f"\n[merchant-dashboard]")
    free_port(8096)
    p = subprocess.Popen(
        [sys.executable, "src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py"],
        cwd=ROOT,
        creationflags=0x00000008,
    )
    print(f"  started pid={p.pid}")
    return wait_for_url("http://127.0.0.1:8096/api/status", "merchant dashboard", timeout=60)


def start_exchange_theater():
    """ACP Exchange Theater — middle pane for demo video."""
    print(f"\n[exchange-theater]")
    free_port(8097)
    p = subprocess.Popen(
        [sys.executable, "src/hermes-skills/merchant/scripts/exchange_theater.py"],
        cwd=ROOT,
        creationflags=0x00000008,
    )
    print(f"  started pid={p.pid}")
    return wait_for_url("http://127.0.0.1:8097/", "exchange theater", timeout=30)


def main():
    print("=" * 60)
    print("Nous Hackathon — startup orchestrator")
    print("=" * 60)

    merchant = get_container("openshell-nous-hackathon-merchant")
    buyer = get_container("openshell-nous-hackathon-hermes")

    if not merchant:
        print("[!!] Merchant sandbox container not found. Start NemoClaw merchant sandbox first.")
        return 1
    if not buyer:
        print("[!!] Buyer sandbox container not found. Start NemoClaw buyer sandbox first.")
        return 1

    print(f"merchant container: {merchant}")
    print(f"buyer container: {buyer}")

    if not start_merchant(merchant):
        return 1
    if not start_buyer(merchant, buyer):
        return 1
    if not start_merchant_dashboard():
        return 1
    if not start_exchange_theater():
        return 1

    print("\n" + "=" * 60)
    print("All services are ready.")
    print("  Buyer dashboard:    http://127.0.0.1:8095")
    print("  Exchange theater:   http://127.0.0.1:8097  (demo middle pane)")
    print("  Merchant dashboard: http://127.0.0.1:8096")
    print("  Registry:           http://127.0.0.1:8090")
    print("  Nous Market ACP:    http://127.0.0.1:8081")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())

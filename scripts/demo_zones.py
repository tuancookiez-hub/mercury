"""Probe WSL/Docker sandbox zones for Mercury demo visibility."""
from __future__ import annotations

import os
import re
import socket
import subprocess
from pathlib import Path


def _run(cmd, timeout=8):
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=isinstance(cmd, str),
        )
        return (p.stdout or "").strip(), p.returncode
    except Exception:
        return "", 1


def _docker_container(pattern: str):
    out, code = _run(["docker", "ps", "--format", "{{.Names}}\t{{.Status}}\t{{.ID}}"])
    if code != 0:
        out, code = _run('wsl.exe -e docker ps --format "{{.Names}}\t{{.Status}}\t{{.ID}}"')
    if code != 0:
        return None
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        name = parts[0]
        if pattern in name:
            return {
                "name": name,
                "short_id": parts[2][:12] if len(parts) > 2 else "",
                "status": parts[1],
            }
    return None


def probe_demo_zones(role: str = "host"):
    """
    role: buyer_ui | merchant_ui | host
    Returns JSON-serializable runtime card for dashboard footers.
    """
    host = socket.gethostname()
    buyer_c = _docker_container("openshell-nous-hackathon-hermes")
    merchant_c = _docker_container("openshell-nous-hackathon-merchant")
    in_docker = Path("/.dockerenv").exists()
    wsl = bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"))

    if role == "buyer_ui":
        ui_zone = "Windows host"
        ui_port = 8095
        agent_zone = (buyer_c or {}).get("name") or "openshell-nous-hackathon-hermes (WSL Docker)"
        acp_zone = (merchant_c or {}).get("name") or "openshell-nous-hackathon-merchant (WSL Docker)"
        headline = "Buyer dashboard"
    elif role == "merchant_ui":
        ui_zone = "Windows host"
        ui_port = 8096
        agent_zone = (merchant_c or {}).get("name") or "openshell-nous-hackathon-merchant (WSL Docker)"
        acp_zone = agent_zone
        headline = "Merchant console"
    else:
        ui_zone = "Windows host"
        ui_port = None
        agent_zone = buyer_c
        acp_zone = merchant_c
        headline = "Mercury demo"

    return {
        "headline": headline,
        "hostname": host,
        "in_docker": in_docker,
        "wsl_hint": wsl,
        "ui": {"zone": ui_zone, "port": ui_port, "label": f"Dashboard UI · {ui_zone} :{ui_port}" if ui_port else ui_zone},
        "buyer_sandbox": buyer_c or {"name": "openshell-nous-hackathon-hermes", "status": "not detected", "short_id": ""},
        "merchant_sandbox": merchant_c or {"name": "openshell-nous-hackathon-merchant", "status": "not detected", "short_id": ""},
        "narrative": {
            "buyer_agent": f"NemoHermes buyer agent · Docker · {(buyer_c or {}).get('name', 'hermes sandbox')}",
            "merchant_acp": f"Nous Market ACP + Stripe · Docker · {(merchant_c or {}).get('name', 'merchant sandbox')}",
        },
        "terminal_hint": "scripts/open_demo_zone_terminals.ps1",
    }
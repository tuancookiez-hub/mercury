#!/usr/bin/env python3
"""
Nous Market process supervisor.

Replaces the fragile orchestrator_start.py with proper supervision:
- PID tracking
- Health probes every 5s
- Auto-restart with bounded retries (3 per 10 min, then give up)
- Structured JSON logs
- Daemon mode
- Status query

Usage:
    python scripts/supervisor.py start
    python scripts/supervisor.py stop
    python scripts/supervisor.py status
    python scripts/supervisor.py restart <service>
"""

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp"
LOG_DIR = ROOT / "logs"
STATE_FILE = TMP / "supervisor.json"
HEALTH_INTERVAL = 5
MAX_RESTARTS = 3
RESTART_WINDOW = 600  # 10 minutes

# Windows: run child Python without flashing new console windows
WIN_FLAGS = 0
if sys.platform == "win32":
    WIN_FLAGS = 0x08000008  # CREATE_NO_WINDOW | DETACHED_PROCESS

LOG_DIR.mkdir(exist_ok=True)
TMP.mkdir(exist_ok=True)


def log(service, level, msg, **kw):
    ts = datetime.utcnow().isoformat() + "Z"
    entry = {"ts": ts, "service": service, "level": level, "msg": msg, **kw}
    print(json.dumps(entry))
    log_file = LOG_DIR / f"{service}.log"
    with open(log_file, "a") as f:
        f.write(json.dumps(entry) + "\n")


def run(cmd, timeout=30, quiet=False):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=True)
    if not quiet and r.returncode != 0:
        print(f"  rc={r.returncode} stderr={r.stderr[:300]}")
    return r.returncode, r.stdout, r.stderr


def get_container(prefix):
    rc, out, _ = run(f'docker ps --format "{{{{.Names}}}}" --filter name={prefix}')
    if rc != 0:
        return None
    for line in out.splitlines():
        if line.strip():
            return line.strip()
    return None


def read_pid(service):
    pid_file = TMP / f"{service}.pid"
    if not pid_file.exists():
        return None
    try:
        return int(pid_file.read_text().strip())
    except:
        return None


def write_pid(service, pid):
    (TMP / f"{service}.pid").write_text(str(pid))


def remove_pid(service):
    (TMP / f"{service}.pid").unlink(missing_ok=True)


def process_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except:
        return False


def health_check(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            r.read()
            return True
    except:
        return False


def free_port(port):
    run(f'powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort {port} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess | Sort-Object -Unique | ForEach-Object {{ Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }}"')


class Service:
    def __init__(self, name, start_fn, health_url, auto_restart=True):
        self.name = name
        self.start_fn = start_fn
        self.health_url = health_url
        self.auto_restart = auto_restart
        self.restarts = []

    def start(self):
        log(self.name, "info", "starting")
        try:
            pid = self.start_fn()
            if pid:
                write_pid(self.name, pid)
            time.sleep(2)  # brief warmup
            return True
        except Exception as e:
            log(self.name, "error", "start failed", error=str(e))
            return False

    def check_health(self):
        if self.health_url:
            return health_check(self.health_url)
        pid = read_pid(self.name)
        return pid and process_alive(pid)

    def restart(self):
        if not self.auto_restart:
            log(self.name, "warn", "unhealthy (auto_restart disabled)")
            return False
        now = time.time()
        self.restarts = [t for t in self.restarts if now - t < RESTART_WINDOW]
        if len(self.restarts) >= MAX_RESTARTS:
            log(self.name, "error", "restart limit exceeded, giving up", restarts=len(self.restarts))
            return False
        self.stop()
        time.sleep(1)
        self.restarts.append(now)
        log(self.name, "warn", "restarting", restart_count=len(self.restarts))
        return self.start()

    def stop(self):
        pid = read_pid(self.name)
        if pid and process_alive(pid):
            log(self.name, "info", "stopping", pid=pid)
            try:
                os.kill(pid, signal.SIGTERM)
                for _ in range(10):
                    if not process_alive(pid):
                        break
                    time.sleep(0.5)
                if process_alive(pid):
                    os.kill(pid, signal.SIGKILL)
            except:
                pass
        remove_pid(self.name)


def start_registry_host():
    """Registry on Windows host — do not restart merchant Docker stack from supervisor."""
    free_port(8090)
    env = os.environ.copy()
    env["MERCHANT_HOST"] = "127.0.0.1"
    env["REGISTRY_HOST"] = "0.0.0.0"
    log_path = LOG_DIR / "registry_stdout.log"
    p = subprocess.Popen(
        [sys.executable, "src/registry/main.py"],
        cwd=ROOT,
        env=env,
        creationflags=WIN_FLAGS,
        stdout=open(log_path, "a"),
        stderr=subprocess.STDOUT,
    )
    return p.pid


def _popen_dashboard(args, env=None):
    kw = {"cwd": ROOT, "creationflags": WIN_FLAGS}
    if env:
        kw["env"] = env
    return subprocess.Popen(args, **kw)


def start_buyer_dashboard():
    free_port(8095)
    env = os.environ.copy()
    env["REGISTRY_HOST"] = "127.0.0.1"
    p = _popen_dashboard(
        [sys.executable, "src/hermes-skills/shopper/scripts/buyer_dashboard.py"],
        env=env,
    )
    return p.pid


def start_merchant_dashboard():
    free_port(8096)
    p = _popen_dashboard(
        [sys.executable, "src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py"],
    )
    return p.pid


def start_exchange_theater():
    free_port(8097)
    p = _popen_dashboard(
        [sys.executable, "src/hermes-skills/merchant/scripts/exchange_theater.py"],
    )
    return p.pid


def ensure_merchant_acp_once(merchant):
    """One-shot sync at supervisor start — not on every health tick."""
    script = ROOT / "scripts" / "restart_merchant_acp_in_sandbox.sh"
    acp = ROOT / "src/hermes-skills/merchant/scripts/acp_server.py"
    run(f'docker cp "{acp}" {merchant}:/sandbox/project/src/hermes-skills/merchant/scripts/acp_server.py', quiet=True)
    run(f'docker cp "{script}" {merchant}:/sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh', quiet=True)
    run(
        f'docker exec {merchant} bash -c "sed -i \'s/\\r$//\' /sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh 2>/dev/null; bash /sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh"',
        timeout=60,
        quiet=True,
    )


SERVICES = []


def init_services(merchant):
    global SERVICES
    SERVICES = [
        Service("registry", start_registry_host, "http://127.0.0.1:8090/merchants"),
        Service("merchant_acp", lambda: None, "http://127.0.0.1:8081/health", auto_restart=False),
        Service("merchant_agent", lambda: None, None, auto_restart=False),
        Service("buyer_dashboard", start_buyer_dashboard, "http://127.0.0.1:8095/api/status"),
        Service("merchant_dashboard", start_merchant_dashboard, "http://127.0.0.1:8096/api/status"),
        Service("exchange_theater", start_exchange_theater, "http://127.0.0.1:8097/"),
    ]


def supervisor_loop():
    while True:
        for svc in SERVICES:
            if not svc.check_health():
                log(svc.name, "warn", "health check failed")
                if not svc.restart():
                    log(svc.name, "error", "cannot restart, manual intervention needed")
        time.sleep(HEALTH_INTERVAL)


def cmd_start():
    merchant = get_container("openshell-nous-hackathon-merchant")
    if not merchant:
        print("Merchant sandbox not found. Start NemoClaw merchant sandbox first.")
        return 1
    init_services(merchant)
    log("supervisor", "info", "ensuring merchant ACP in docker (one-shot)")
    ensure_merchant_acp_once(merchant)
    log("supervisor", "info", "starting all services", merchant=merchant)
    for svc in SERVICES:
        if not svc.start():
            log(svc.name, "error", "initial start failed")
    state = {"merchant": merchant, "started": datetime.utcnow().isoformat() + "Z"}
    STATE_FILE.write_text(json.dumps(state, indent=2))
    log("supervisor", "info", "entering supervision loop")
    supervisor_loop()
    return 0


def cmd_stop():
    if not STATE_FILE.exists():
        print("Not running.")
        return 0
    merchant = json.loads(STATE_FILE.read_text())["merchant"]
    init_services(merchant)
    log("supervisor", "info", "stopping all services")
    for svc in SERVICES:
        svc.stop()
    STATE_FILE.unlink()
    print("Stopped.")
    return 0


def cmd_status():
    if not STATE_FILE.exists():
        print("Not running.")
        return 0
    merchant = json.loads(STATE_FILE.read_text())["merchant"]
    init_services(merchant)
    print(f"Merchant: {merchant}\n")
    print(f"{'Service':<25} {'Status':<10} {'PID':<10}")
    print("-" * 50)
    for svc in SERVICES:
        healthy = svc.check_health()
        pid = read_pid(svc.name)
        status = "✅ healthy" if healthy else "❌ down"
        pid_str = str(pid) if pid else "-"
        print(f"{svc.name:<25} {status:<10} {pid_str:<10}")
    return 0


def cmd_restart(name):
    if not STATE_FILE.exists():
        print("Not running.")
        return 1
    merchant = json.loads(STATE_FILE.read_text())["merchant"]
    init_services(merchant)
    for svc in SERVICES:
        if svc.name == name:
            svc.restart()
            print(f"Restarted {name}")
            return 0
    print(f"Unknown service: {name}")
    return 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "start":
        sys.exit(cmd_start())
    elif cmd == "stop":
        sys.exit(cmd_stop())
    elif cmd == "status":
        sys.exit(cmd_status())
    elif cmd == "restart" and len(sys.argv) == 3:
        sys.exit(cmd_restart(sys.argv[2]))
    else:
        print(__doc__)
        sys.exit(1)

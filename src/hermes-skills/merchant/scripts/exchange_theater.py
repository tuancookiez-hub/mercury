#!/usr/bin/env python3
"""
ACP Exchange Theater — middle pane for demo video (Option A).

Serves a live timeline of ACP exchange events at http://127.0.0.1:8097/
Background thread polls merchant ACP GET /api/exchange/recent on :8081.
Browser /api/events reads from in-memory cache (no per-request ACP hop).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("EXCHANGE_THEATER_PORT", "8097"))
ACP_BASE = os.environ.get("EXCHANGE_ACP_BASE", "http://127.0.0.1:8081").rstrip("/")
ACP_POLL_SEC = float(os.environ.get("EXCHANGE_ACP_POLL_SEC", "1.5"))
ACP_TIMEOUT_SEC = float(os.environ.get("EXCHANGE_ACP_TIMEOUT_SEC", "4"))

THEATER_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>ACP Exchange Theater</title>
<style>
  :root {
    --bg: #0a0f1a;
    --panel: #111827;
    --border: #1e3a2f;
    --green: #76b900;
    --text: #e8eef4;
    --muted: #8b9cb3;
    --shopper: #5ec4ff;
    --merchant: #76b900;
    --stripe: #635bff;
    --trust: #f5c36b;
    --err: #f07178;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: "Segoe UI", system-ui, sans-serif;
    background: var(--bg);
    color: var(--text);
    height: 100vh;
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }
  header {
    padding: 14px 18px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  header h1 {
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--green);
  }
  header .sub {
    margin-top: 4px;
    font-size: 11px;
    color: var(--muted);
  }
  .live {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    color: var(--green);
    margin-top: 8px;
  }
  .live::before {
    content: "";
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--green);
    animation: pulse 1.2s ease-in-out infinite;
  }
  @keyframes pulse { 50% { opacity: 0.35; } }
  #feed {
    flex: 1;
    overflow-y: auto;
    overflow-x: hidden;
    padding: 12px 14px 24px;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: 12px;
    line-height: 1.45;
  }
  #feedStack {
    width: 100%;
  }
  .row {
    padding: 10px 12px;
    margin-bottom: 8px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: rgba(17, 24, 39, 0.85);
    animation: riseIn 0.4s ease;
  }
  .row.new { border-color: var(--green); box-shadow: 0 0 12px rgba(118, 185, 0, 0.15); }
  .row.err { border-color: rgba(240, 113, 120, 0.5); }
  @keyframes fadeIn { from { opacity: 0; transform: translateY(14px); } }
  @keyframes riseIn { from { opacity: 0; transform: translateY(18px); } to { opacity: 1; transform: translateY(0); } }
  .meta { color: var(--muted); font-size: 10px; margin-bottom: 4px; }
  .actor {
    display: inline-block;
    font-size: 10px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 2px 6px;
    border-radius: 4px;
    margin-right: 8px;
  }
  .actor.shopper_agent { background: rgba(94, 196, 255, 0.2); color: var(--shopper); }
  .actor.merchant_acp { background: rgba(118, 185, 0, 0.2); color: var(--merchant); }
  .actor.stripe { background: rgba(99, 91, 255, 0.25); color: #a89cff; }
  .actor.trust { background: rgba(245, 195, 107, 0.2); color: var(--trust); }
  .summary { color: var(--text); }
  .empty {
    color: var(--muted);
    text-align: center;
    padding: 48px 16px;
    font-size: 13px;
  }
  footer {
    padding: 8px 14px;
    font-size: 10px;
    color: var(--muted);
    border-top: 1px solid var(--border);
  }
</style>
</head>
<body>
<header>
  <h1>ACP Exchange Theater</h1>
  <div class="sub">Shopper agent ↔ Merchant ACP · live protocol trace</div>
  <div class="live" id="status">LIVE · polling</div>
</header>
<div id="feed"><div id="feedStack"><div class="empty">Waiting for exchange events… Place an order on the buyer dashboard (:8095).</div></div></div>
<footer>Nous Market · <span id="traceHint">—</span></footer>
<script>
let lastId = 0;
let seen = new Set();
const feed = document.getElementById('feed');
const stack = document.getElementById('feedStack');

function actorClass(a) {
  if (a === 'shopper_agent') return 'shopper_agent';
  if (a === 'stripe') return 'stripe';
  if (a === 'trust') return 'trust';
  return 'merchant_acp';
}

function fmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function renderRow(ev, isNew) {
  const div = document.createElement('div');
  div.className = 'row' + (isNew ? ' new' : '') + (ev.status === 'error' ? ' err' : '');
  div.dataset.id = ev.id;
  const path = ev.acp_path ? (ev.acp_method || 'GET') + ' ' + ev.acp_path : '';
  div.innerHTML =
    '<div class="meta">' + fmtTime(ev.ts) +
    (ev.trace_id ? ' · <span style="color:#76b900">' + ev.trace_id + '</span>' : '') +
    (path ? ' · ' + path : '') + '</div>' +
    '<span class="actor ' + actorClass(ev.actor) + '">' + (ev.actor || 'agent') + '</span>' +
    '<span class="summary">' + escapeHtml(ev.summary || '') + '</span>';
  return div;
}

function escapeHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

const MAX_ROWS = 120;

function appendRow(ev, isNew) {
  const empty = stack.querySelector('.empty');
  if (empty) empty.remove();
  const row = renderRow(ev, isNew);
  stack.insertBefore(row, stack.firstChild);
  while (stack.querySelectorAll('.row').length > MAX_ROWS) {
    const last = stack.querySelector('.row:last-child');
    if (last) last.remove();
  }
  feed.scrollTop = 0;
}

async function poll() {
  try {
    const url = '/api/events?since_id=' + lastId;
    const r = await fetch(url);
    const d = await r.json();
    if (d.acp_error && (!d.events || d.events.length === 0)) {
      document.getElementById('status').textContent = 'LIVE · ACP reconnecting…';
      return;
    }
    if (!d.events || d.events.length === 0) {
      document.getElementById('status').textContent = 'LIVE · polling (no new events)';
      return;
    }
    let latestTrace = '';
    const incoming = d.events.filter(ev => !seen.has(ev.id)).sort((a, b) => a.id - b.id);
    if (incoming.length === 0) {
      document.getElementById('status').textContent = 'LIVE · polling (no new events)';
      return;
    }
    for (const ev of incoming) {
      seen.add(ev.id);
      lastId = Math.max(lastId, ev.id);
      latestTrace = ev.trace_id || latestTrace;
      appendRow(ev, true);
    }
    if (latestTrace) document.getElementById('traceHint').textContent = 'trace ' + latestTrace;
    document.getElementById('status').textContent = 'LIVE · ' + seen.size + ' event(s)';
    setTimeout(() => stack.querySelectorAll('.row.new').forEach(el => el.classList.remove('new')), 800);
  } catch (e) {
    document.getElementById('status').textContent = 'OFFLINE · ' + e.message;
  }
}

async function bootstrap() {
  try {
    const r = await fetch('/api/events?tail=30');
    const d = await r.json();
    if (d.events && d.events.length) {
      stack.innerHTML = '';
      const sorted = [...d.events].sort((a, b) => a.id - b.id);
      for (const ev of sorted) {
        seen.add(ev.id);
        lastId = Math.max(lastId, ev.id);
        appendRow(ev, false);
      }
      feed.scrollTop = 0;
    }
  } catch (_) {}
  poll();
  setInterval(poll, 1500);
}
bootstrap();
</script>
</body>
</html>
"""


class AcpEventCache:
    """Single background poller — avoids thread storms from browser polling."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[dict] = []
        self._merchant_id: str | None = None
        self._last_ok = 0.0
        self._last_error: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="acp-poller", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _fetch_acp(self) -> None:
        url = f"{ACP_BASE}/api/exchange/recent?tail=250"
        try:
            with urllib.request.urlopen(url, timeout=ACP_TIMEOUT_SEC) as resp:
                raw = resp.read()
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            events = payload.get("events") or []
            if not isinstance(events, list):
                events = []
            with self._lock:
                self._events = events
                self._merchant_id = payload.get("merchant_id")
                self._last_ok = time.time()
                self._last_error = None
        except Exception as e:
            with self._lock:
                self._last_error = str(e)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._fetch_acp()
            self._stop.wait(ACP_POLL_SEC)

    def query(self, since_id: int | None, tail: int | None, limit: int | None) -> bytes:
        with self._lock:
            events = list(self._events)
            merchant_id = self._merchant_id
            last_error = self._last_error
            last_ok = self._last_ok

        if since_id is not None:
            events = [e for e in events if int(e.get("id") or 0) > since_id]
        if tail is not None and tail > 0:
            events = events[-tail:]
        if limit is not None and limit > 0:
            events = events[-limit:]

        out: dict = {"events": events}
        if merchant_id:
            out["merchant_id"] = merchant_id
        if last_error and (time.time() - last_ok) > ACP_POLL_SEC * 2:
            out["acp_error"] = last_error
            out["acp_base"] = ACP_BASE
        return json.dumps(out).encode("utf-8")


CACHE = AcpEventCache()


def _safe_write(handler: BaseHTTPRequestHandler, data: bytes) -> None:
    try:
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("[exchange_theater] " + (fmt % args) + "\n")

    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path in ("/", "/exchange", "/theater"):
                body = THEATER_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                _safe_write(self, body)
                return
            if parsed.path == "/api/events":
                qs = parse_qs(parsed.query)
                since_id = int(qs["since_id"][0]) if "since_id" in qs else None
                tail = int(qs["tail"][0]) if "tail" in qs else None
                limit = int(qs["limit"][0]) if "limit" in qs else None
                data = CACHE.query(since_id, tail, limit)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                _safe_write(self, data)
                return
            self.send_response(404)
            self.end_headers()
        except Exception as e:
            sys.stderr.write(f"[exchange_theater] handler error: {e}\n")
            try:
                self.send_response(500)
                self.end_headers()
            except Exception:
                pass


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    CACHE.start()
    server = ThreadedHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"ACP Exchange Theater http://127.0.0.1:{PORT}/  (ACP feed: {ACP_BASE}, poll={ACP_POLL_SEC}s)")
    try:
        server.serve_forever()
    finally:
        CACHE.stop()


if __name__ == "__main__":
    main()
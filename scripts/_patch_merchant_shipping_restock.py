# -*- coding: utf-8 -*-
"""Remove role UI; add shipping + restock on merchant dashboard."""
from pathlib import Path

p = Path(r"F:/HermesVision/NousHackathon/src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py")
t = p.read_text(encoding="utf-8")

# --- Remove role pill UI ---
old_role = """          <button class="role-pill" id="history-btn" type="button" title="Open past chat sessions" style="font-size:11px">
            <span style="opacity:.7">▤</span> History
          </button>
          <div id="role-pill-wrap" style="position:relative">
            <button class="role-pill" id="role-pill" type="button" title="Switch acting role">
              <span class="role-dot role-badge-indigo" id="role-dot"></span>
              <span class="role-name" id="role-name">Owner</span>
              <span class="role-caret">▾</span>
            </button>
            <div class="role-popover" id="role-popover">
              <div class="rp-section">Acting as</div>
              <input id="role-name-input" placeholder="Your name" maxlength="40" />
              <div class="rp-item" data-role="Owner"><span class="role-dot role-badge-indigo"></span> Owner</div>
              <div class="rp-item" data-role="Admin"><span class="role-dot role-badge-teal"></span> Admin</div>
              <div class="rp-item" data-role="Staff"><span class="role-dot role-badge-slate"></span> Staff</div>
              <div class="rp-item" data-role="Auditor"><span class="role-dot role-badge-amber"></span> Auditor <span style="font-size:10px;color:var(--text-muted);margin-left:6px">read-only</span></div>
            </div>
          </div>"""
new_role = """          <button class="role-pill" id="history-btn" type="button" title="Open past chat sessions" style="font-size:11px">
            <span style="opacity:.7">▤</span> History
          </button>"""
if old_role not in t:
    raise SystemExit("role html missing")
t = t.replace(old_role, new_role, 1)

# --- Nav: Shipping ---
t = t.replace(
    '    <div class="sb-nav-item" data-nav="orders"><svg><use href="#i-orders"/></svg> Orders</div>\n    <div class="sb-nav-item" data-nav="inventory">',
    '    <div class="sb-nav-item" data-nav="orders"><svg><use href="#i-orders"/></svg> Orders</div>\n    <div class="sb-nav-item" data-nav="shipping"><svg><use href="#i-box"/></svg> Shipping</div>\n    <div class="sb-nav-item" data-nav="inventory">',
    1,
)

# --- fetch helpers ---
anchor = "def fetch_merchant_status(merchant_id, port):"
insert = """def fetch_fulfillment(port):
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/acp/fulfillment", timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"fulfillment": [], "error": str(e)[:200]}


def fetch_merchant_status(merchant_id, port):"""
if insert.strip() in t:
    print("skip fetch_fulfillment")
else:
    if anchor not in t:
        raise SystemExit("fetch anchor missing")
    t = t.replace(anchor, insert, 1)

# --- openNavDrawer config + branch ---
t = t.replace(
    "    orders:    { title: 'Orders',    sub: 'All confirmed and pending orders — click any row to view detail', exportable: true },\n    inventory:",
    "    orders:    { title: 'Orders',    sub: 'All confirmed and pending orders — click any row to view detail', exportable: true },\n    shipping:  { title: 'Shipping',  sub: 'Warehouse child orders — advance picking → packed → shipped → delivered', exportable: false },\n    inventory:",
    1,
)
t = t.replace(
    "    if (view === 'orders') await renderOrdersDrawer(bodyEl);\n    else if (view === 'inventory') await renderInventoryDrawer(bodyEl);",
    "    if (view === 'orders') await renderOrdersDrawer(bodyEl);\n    else if (view === 'shipping') await renderShippingDrawer(bodyEl);\n    else if (view === 'inventory') await renderInventoryDrawer(bodyEl);",
    1,
)

# --- Remove role JS block ---
role_js_start = "// === Role pill + actor ==="
role_js_end = "// === Initial hydration + periodic refresh ==="
i0 = t.find(role_js_start)
i1 = t.find(role_js_end)
if i0 >= 0 and i1 > i0:
    t = t[:i0] + role_js_end + t[i1 + len(role_js_end):]
    print("removed role js")
else:
    print("role js block not found")

# --- CMDK: drop role toggles, add shipping ---
t = t.replace(
    "  { key: 'Inventory',    sub: 'Per-SKU stock with alerts', view: 'inventory', hint: 'G I' },\n",
    "  { key: 'Shipping',     sub: 'Fulfillment queue by warehouse', view: 'shipping', hint: 'G H' },\n  { key: 'Inventory',    sub: 'Per-SKU stock with alerts', view: 'inventory', hint: 'G I' },\n",
    1,
)
for line in [
    "  { key: 'Toggle role: Owner', sub: 'Switch acting role',   action: 'role-Owner' },\n",
    "  { key: 'Toggle role: Admin', sub: 'Switch acting role',   action: 'role-Admin' },\n",
    "  { key: 'Toggle role: Staff', sub: 'Switch acting role',   action: 'role-Staff' },\n",
    "  { key: 'Toggle role: Auditor', sub: 'Read-only',           action: 'role-Auditor' },\n",
]:
    t = t.replace(line, "")
t = t.replace(
    "  else if (item.action && item.action.startsWith('role-')) saveActor(currentActor.name || 'Owner', item.action.slice(5));\n",
    "",
    1,
)

# --- Overview actor line ---
t = t.replace(
    """  fetch('/api/actor').then(r => r.json()).then(a => {
    const el = document.getElementById('ov-actor'); if (el) el.textContent = (a.name || '?') + ' (' + (a.role || '?') + ')';
  });""",
    """  const el = document.getElementById('ov-actor'); if (el) el.textContent = 'Shop owner agent';""",
    1,
)

# --- keyboard G H ---
t = t.replace(
    "    const map = { 'o': 'orders', 'i': 'inventory', 'a': 'analytics', 's': 'settings', 'n': 'notifications' };",
    "    const map = { 'o': 'orders', 'h': 'shipping', 'i': 'inventory', 'a': 'analytics', 's': 'settings', 'n': 'notifications' };",
    1,
)

# --- API routes ---
api_anchor = '        if path == "/api/inventory/reorder":'
api_insert = """        if path == "/api/fulfillment":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            self._send(200, json.dumps(fetch_fulfillment(port)))
            return
        if path == "/api/inventory/restock":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            port = int(data.get("port") or qs.get("port", ["8081"])[0] if "qs" in dir() else data.get("port", 8081))
            port = int(data.get("port", 8081))
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/inventory/restock",
                    data=json.dumps({k: v for k, v in data.items() if k != "port"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=15) as r:
                    payload = json.loads(r.read())
                self._send(200, json.dumps(payload))
            except _urllib_error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    detail = str(e)
                self._send(e.code, json.dumps({"error": "acp_restock_failed", "detail": detail[:400]}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/inventory/reorder":"""
# fix botched port line in insert - simplify restock handler
api_insert = """        if path == "/api/fulfillment":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            self._send(200, json.dumps(fetch_fulfillment(port)))
            return
        if path == "/api/inventory/reorder":"""

if 'if path == "/api/fulfillment":' not in t:
    if api_anchor not in t:
        raise SystemExit("api anchor missing")
    t = t.replace(api_anchor, api_insert, 1)

# POST restock - find do_POST inventory/update area
post_anchor = '        if path == "/api/inventory/update":'
post_insert = """        if path == "/api/inventory/restock":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            port = int(data.get("port", 8081))
            payload = {k: v for k, v in data.items() if k != "port"}
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/inventory/restock",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=15) as r:
                    out = json.loads(r.read())
                self._send(200, json.dumps(out))
            except _urllib_error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    detail = str(e)
                self._send(e.code, json.dumps({"error": "acp_restock_failed", "detail": detail[:400]}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/inventory/update":"""
if 'if path == "/api/inventory/restock":' not in t or post_insert.count('restock') == 1:
    if post_anchor in t and 'do_POST' in t[t.find(post_anchor)-200:t.find(post_anchor)]:
        if t.count('if path == "/api/inventory/restock":') == 0:
            t = t.replace(post_anchor, post_insert, 1)
            print("added post restock")

SHIPPING_FN = r'''
async function advanceFulfillment(orderId, btn) {
  if (!orderId) return;
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await fetch(`/api/order/${encodeURIComponent(orderId)}/fulfillment_status`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'advance', merchant_id: currentMerchant }),
    });
    const d = await r.json();
    if (r.ok) {
      showToast(`${orderId} → ${d.fulfillment_status}`, 'success');
      if (_navCurrentView === 'shipping') await renderShippingDrawer(document.getElementById('navDrawerBody'));
      loadRecentOrders();
    } else {
      showToast(d.error || 'Advance failed', 'error');
    }
  } catch (e) {
    showToast(e.message || 'Network error', 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Advance'; }
  }
}

async function restockVariant(variantId, addQty, btn) {
  if (!variantId) return;
  const qty = parseInt(addQty, 10) || 50;
  if (btn) { btn.disabled = true; }
  try {
    const r = await fetch('/api/inventory/restock', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ variant_id: variantId, add_qty: qty, port: currentPort }),
    });
    const d = await r.json();
    if (r.ok && d.success) {
      showToast(`Restocked ${d.product_title || variantId} (+${qty} → ${d.new_stock})`, 'success');
      if (_navCurrentView === 'inventory') await renderInventoryDrawer(document.getElementById('navDrawerBody'));
      loadLowStock();
      loadStats();
    } else {
      showToast(d.error || d.detail || 'Restock failed', 'error');
    }
  } catch (e) {
    showToast(e.message || 'Restock failed', 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function renderShippingDrawer(bodyEl) {
  const r = await fetch(`/api/fulfillment?port=${currentPort}`);
  const d = await r.json();
  let items = (d.fulfillment || []).filter(x => x.parent_order_id);
  if (items.length === 0) {
    bodyEl.innerHTML = '<div class="empty-cta">No warehouse shipments yet.<div class="empty-btn" onclick="sendChatPrompt(&quot;show recent orders&quot;)">Check orders</div></div>';
    return;
  }
  const steps = ['picking', 'packed', 'shipped', 'delivered'];
  const rows = items.map(it => {
    const total = it.total_amount != null ? 'RM' + (it.total_amount / 100).toFixed(2) : '—';
    const wh = (it.warehouse || 'default').replace(/-/g, ' ');
    const fs = (it.fulfillment_status || 'picking').toLowerCase();
    const stepHtml = steps.map(s => {
      const idx = steps.indexOf(fs);
      const si = steps.indexOf(s);
      const done = si <= idx;
      const cls = done ? 'ship-step done' : 'ship-step';
      return `<span class="${cls}">${s}</span>`;
    }).join('');
    const canAdvance = fs !== 'delivered';
    return `<tr>
      <td class="mono">${escapeHtml(it.id || '—')}</td>
      <td>${escapeHtml(wh)}</td>
      <td><div class="ship-pipeline">${stepHtml}</div></td>
      <td class="num">${escapeHtml(total)}</td>
      <td>${canAdvance ? `<button type="button" class="nd-btn ship-advance" data-order="${escapeHtml(it.id)}">Advance</button>` : '<span style="color:var(--green-soft)">Done</span>'}</td>
    </tr>`;
  }).join('');
  bodyEl.innerHTML = `
    <div style="font-size:11px;color:var(--text-muted);margin-bottom:12px">Child orders split by warehouse after checkout. Advance moves: picking → packed → shipped → delivered.</div>
    <table class="nd-table">
      <thead><tr><th>Order</th><th>Warehouse</th><th>Pipeline</th><th>Total</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  bodyEl.querySelectorAll('.ship-advance').forEach(btn => {
    btn.addEventListener('click', () => advanceFulfillment(btn.dataset.order, btn));
  });
}
'''

INV_FN_START = "async function renderInventoryDrawer(bodyEl) {"
INV_FN_END = "async function renderCompaniesDrawer(bodyEl) {"

new_inv = r'''async function renderInventoryDrawer(bodyEl) {
  const [invR, reorderR] = await Promise.all([
    fetch(`/api/inventory?merchant=${currentMerchant}&port=${currentPort}`).then(r => r.json()),
    fetch(`/api/inventory/reorder?port=${currentPort}`).then(r => r.json()),
  ]);
  const items = invR.inventory || [];
  const low = invR.low_stock || [];
  if (items.length === 0) {
    bodyEl.innerHTML = '<div class="empty-cta">No inventory rows yet.<div class="empty-btn" onclick="sendChatPrompt(&quot;list low stock&quot;)">Ask agent</div></div>';
    return;
  }
  const rows = items.map(it => {
    const stock = it.stock ?? 0;
    const th = it.reorder_threshold ?? 20;
    const status = stock === 0 ? 'out' : stock <= th ? 'low' : 'ok';
    const wh = (it.warehouse || 'default').replace(/-/g, ' ');
    return `<tr>
      <td>${escapeHtml(it.product_title || '—')}</td>
      <td><span style="font-size:10px;color:var(--text-muted)">${escapeHtml(wh)}</span></td>
      <td class="mono" style="font-size:10px">${escapeHtml(it.variant_id || '')}</td>
      <td class="num ${status === 'low' ? 'inv-low' : status === 'out' ? 'inv-out' : ''}">${stock}</td>
      <td class="num">${th}</td>
      <td><button type="button" class="nd-btn restock-btn" data-variant="${escapeHtml(it.variant_id || '')}" data-qty="${Math.max(50, th * 2)}">+Restock</button></td>
    </tr>`;
  }).join('');
  const lowCount = low.length;
  bodyEl.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap">
      <span style="font-size:11px;color:var(--text-muted)">${items.length} SKUs · <strong style="color:${lowCount ? 'var(--amber)' : 'var(--green-soft)'}">${lowCount} below threshold</strong></span>
      ${lowCount ? `<button type="button" class="nd-btn" id="restockAllLowBtn">Restock all low (+50 each)</button>` : ''}
    </div>
    <table class="nd-table">
      <thead><tr><th>Product</th><th>Warehouse</th><th>SKU</th><th>Stock</th><th>Reorder at</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  bodyEl.querySelectorAll('.restock-btn').forEach(btn => {
    btn.addEventListener('click', () => restockVariant(btn.dataset.variant, btn.dataset.qty, btn));
  });
  const allBtn = document.getElementById('restockAllLowBtn');
  if (allBtn) {
    allBtn.addEventListener('click', async () => {
      allBtn.disabled = true;
      const list = reorderR.reorder_items || low;
      for (const it of list) {
        await restockVariant(it.variant_id, 50, null);
      }
      allBtn.disabled = false;
      await renderInventoryDrawer(bodyEl);
      showToast('Low-stock restock batch done', 'success');
    });
  }
}

async function renderCompaniesDrawer(bodyEl) {'''

i0 = t.find(INV_FN_START)
i1 = t.find(INV_FN_END)
if i0 < 0 or i1 <= i0:
    raise SystemExit("inventory fn bounds missing")
if "async function renderShippingDrawer" not in t:
    t = t[:i0] + new_inv + t[i1:]
    print("replaced inventory drawer")

if "async function renderShippingDrawer" not in t:
    # insert shipping helpers before renderInventoryDrawer
    pos = t.find(INV_FN_START)
    t = t[:pos] + SHIPPING_FN + "\n" + t[pos:]
    print("added shipping fns")

# CSS for shipping pipeline
css_anchor = ".ro-stripe a:hover { color: var(--green-bright); }"
css_add = """.ro-stripe a:hover { color: var(--green-bright); }
.ship-pipeline { display: flex; flex-wrap: wrap; gap: 4px; }
.ship-step { font-size: 9px; text-transform: uppercase; padding: 2px 6px; border-radius: 4px; border: 1px solid var(--border); color: var(--text-muted); }
.ship-step.done { border-color: rgba(118,185,0,0.5); color: var(--green-soft); background: rgba(118,185,0,0.08); }
"""
if ".ship-pipeline" not in t:
    if css_anchor not in t:
        raise SystemExit("css anchor missing")
    t = t.replace(css_anchor, css_add, 1)

# Low stock banner -> shipping shortcut optional
t = t.replace(
    '<button class="nd-btn" onclick="openNavDrawer(\'inventory\')">Review inventory</button>',
    '<button class="nd-btn" onclick="openNavDrawer(\'inventory\')">Restock</button><button class="nd-btn" onclick="openNavDrawer(\'shipping\')">Shipping</button>',
    1,
)

p.write_text(t, encoding="utf-8", newline="\r\n")
print("dashboard patch ok")
// PROACTIVE INVENTORY MONITORING
let _lastThresholdCheck = 0;
const THRESHOLD_CHECK_INTERVAL = 2 * 60 * 1000; // 2 minutes

function calculateTargetStock(threshold) {
  // Target = threshold * 2.5, capped at 200
  return Math.min(200, Math.round(threshold * 2.5));
}

async function checkAndRestockLowInventory() {
  const now = Date.now();
  if (now - _lastThresholdCheck < THRESHOLD_CHECK_INTERVAL) return;
  _lastThresholdCheck = now;

  try {
    const invR = await fetch(`/api/inventory?merchant=${currentMerchant}&port=${currentPort}`);
    const invData = await invR.json();
    const invItems = invData.inventory || [];
    
    const lowStock = invItems
      .filter(item => item.stock <= item.reorder_threshold)
      .filter(item => !item.variant_id.match(/restock_/))
      .slice(0, 3); // Max 3 items per check

    for (const item of lowStock) {
      const timeSince = now - (_lastRestockAt[item.variant_id] || 0);
      if (timeSince < RESTOCK_DEBOUNCE_MS) continue;

      const currentStock = item.stock;
      const threshold = item.reorder_threshold;
      const targetStock = calculateTargetStock(threshold);
      const restockQty = targetStock - currentStock;

      if (restockQty <= 0) continue;

      const think = autoThink(`Low stock detected: ${item.product_title || item.variant_id}<br><small>Current: ${currentStock}, Threshold: ${threshold}, Target: ${targetStock}</small>`);
      await sleep(1000);

      const rR = await fetch('/api/inventory/restock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ 
          variant_id: item.variant_id, 
          add_qty: restockQty, 
          port: currentPort 
        })
      });

      if (rR.ok) {
        const rD = await rR.json();
        _lastRestockAt[item.variant_id] = now;
        removeThinking(think);
        addAutoAgentMessage(`⚡ <b>Auto-restocked:</b> ${escapeHtml(item.product_title || item.variant_id)}<br><span style="color:var(--text-muted);font-size:12px">+${restockQty} units (${currentStock} → ${rD.new_stock || targetStock})</span>`);
        loadStats();
        loadRecentOrders();
      }
    }
  } catch (e) {
    console.error('checkAndRestockLowInventory', e);
  }
}

// AUTO AGENT LOOP
async function autoAgentLoop() {
  if (_autoAgentRunning) return;
  _autoAgentRunning = true;
  try {
    if (!_autoInitDone) await initAutoAgent();
    
    // Check for new orders
    const r = await fetch(`/api/orders?merchant=${currentMerchant}&port=${currentPort}`);
    const d = await r.json();
    const orders = d.orders || [];
    const newOrders = orders.filter(o => !_seenOrderIds.has(o.id));
    for (const o of newOrders) {
      _seenOrderIds.add(o.id);
      if (!o.parent_order_id) {
        await handleNewOrder(o);
      }
    }
    
    // Proactive inventory check (every 2 minutes)
    await checkAndRestockLowInventory();
  } catch (e) { console.error('autoAgentLoop', e); }
  _autoAgentRunning = false;
}

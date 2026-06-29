import { useCallback, useMemo, useRef, useState } from 'react'
import { Sidebar } from './components/Sidebar'
import { ChatWindow } from './components/ChatWindow'
import { OrderDetailsModal } from './components/OrderDetailsModal'
import {
  confirmCart,
  getSession,
  patchSession,
  sendIntent,
} from './api'
import {
  computeCartTotals,
  mergeCartItems,
  type BackendMessage,
  type BackendSession,
  type CartItem,
  type ChatMessage,
  type ConfirmedMessage,
  type Shipment,
} from './types'

// Local-only message ids (separate from server-side sequence numbers).
const newId = (() => {
  let n = 0
  return () => `m_${Date.now().toString(36)}_${(++n).toString(36)}`
})()

interface PendingOrder {
  parentOrderId: string
  totalCents: number
  itemCount: number
  merchantName: string
  shipments: Shipment[]
  confirmedAt: number
}

export default function App() {
  // The currently active session id, or null for a brand new chat.
  const [sessionId, setSessionId] = useState<string | null>(null)
  // Messages visible in the chat timeline.
  const [messages, setMessages] = useState<ChatMessage[]>([])
  // The most recent cart's message id (so the next user message can merge
  // into the same card rather than creating a new one).
  const [cartMessageId, setCartMessageId] = useState<string | null>(null)
  // The id of the last ConfirmedMessage — kept separate from cartMessageId so
  // that a fresh intent after a checkout can produce a brand-new cart without
  // accidentally overwriting the confirmation card.
  const lastConfirmedIdRef = useRef<string | null>(null)
  // Composer input is owned here so the textarea stays controlled.
  const [composerValue, setComposerValue] = useState('')
  const [busy, setBusy] = useState(false)
  // The status text shown inside the animated thinking bubble while the
  // backend is processing an intent request. The parent updates it over time.
  const [status, setStatus] = useState('Thinking')
  // The order currently shown in the modal overlay.
  const [openOrderId, setOpenOrderId] = useState<string | null>(null)

  // ---- Helpers --------------------------------------------------------------

  const appendMessage = useCallback((m: ChatMessage) => {
    setMessages((prev) => [...prev, m])
  }, [])

  const replaceCartMessage = useCallback(
    (id: string, items: CartItem[], total: number, agentNote: string) => {
      setMessages((prev) =>
        prev.map((m) => {
          if (m.id !== id || m.kind !== 'cart') return m
          return {
            ...m,
            items,
            total_cents: total,
            agentNote,
          } as ChatMessage
        }),
      )
    },
    [],
  )

  // Persist pending cart to backend metadata so it survives reload.
  const persistPendingCart = useCallback(
    async (sid: string, items: CartItem[] | null) => {
      try {
        await patchSession(sid, { cart: items ?? [] })
      } catch (e) {
        // eslint-disable-next-line no-console
        console.warn('persistPendingCart failed', e)
      }
    },
    [],
  )

  const persistLastOrder = useCallback(
    async (sid: string, order: PendingOrder | null) => {
      try {
        await patchSession(sid, {
          last_order: order
            ? {
                parent_order_id: order.parentOrderId,
                child_order_ids: order.shipments.map((s) => s.order_id),
                total_cents: order.totalCents,
                item_count: order.itemCount,
                merchant_name: order.merchantName,
                shipments: order.shipments,
                confirmed_at: order.confirmedAt,
              }
            : null,
        })
      } catch (e) {
        // eslint-disable-next-line no-console
        console.warn('persistLastOrder failed', e)
      }
    },
    [],
  )

  // ---- Loading / restoring a session ----------------------------------------

  const loadSession = useCallback(
    async (sid: string) => {
      let data: BackendSession
      try {
        data = await getSession(sid)
      } catch (e) {
        // eslint-disable-next-line no-console
        console.error('loadSession failed', e)
        return
      }

      setSessionId(sid)
      setComposerValue('')
      setBusy(false)
      setOpenOrderId(null)
      lastConfirmedIdRef.current = null

      // 1. Replay all backend messages as plain text bubbles.
      const replayed: ChatMessage[] = []
      for (const bm of data.messages as BackendMessage[]) {
        replayed.push({
          id: newId(),
          role: bm.role === 'user' ? 'user' : 'agent',
          kind: 'text',
          content: bm.content,
        })
      }

      // 2. Reconstruct pending cart from metadata.cart (if present).
      const pendingCart: CartItem[] = data.metadata?.cart ?? []
      let lastCartId: string | null = null
      if (pendingCart.length > 0) {
        const id = newId()
        lastCartId = id
        const total = computeCartTotals(pendingCart)
        replayed.push({
          id,
          role: 'agent',
          kind: 'cart',
          items: pendingCart,
          agentNote: `You have ${pendingCart.length} item${
            pendingCart.length === 1 ? '' : 's'
          } ready to check out.`,
          total_cents: total,
        })
      }

      // 3. Reconstruct the last confirmed order as an inline card.
      const last = data.metadata?.last_order
      if (last) {
        const id = newId()
        lastConfirmedIdRef.current = id
        const cm: ConfirmedMessage = {
          id,
          role: 'agent',
          kind: 'confirmed',
          parentOrderId: last.parent_order_id,
          totalCents: last.total_cents,
          itemCount: last.item_count,
          merchantName: last.merchant_name,
          shipments: last.shipments,
          confirmedAt: last.confirmed_at,
        }
        replayed.push(cm)
      }

      setMessages(replayed)
      setCartMessageId(lastCartId)
    },
    [],
  )

  // ---- New chat --------------------------------------------------------------

  const startNewChat = useCallback(() => {
    setSessionId(null)
    setMessages([])
    setCartMessageId(null)
    setComposerValue('')
    setBusy(false)
    setOpenOrderId(null)
    lastConfirmedIdRef.current = null
  }, [])

  // ---- Sending a message -----------------------------------------------------

  const send = useCallback(
    async (text: string) => {
      // Echo the user's request as a persistent text bubble.
      appendMessage({ id: newId(), role: 'user', kind: 'text', content: text })

      const thinkingId = newId()
      appendMessage({ id: thinkingId, role: 'agent', kind: 'thinking', status: 'Parsing intent' })
      setStatus('Parsing intent')

      // If we're starting fresh, get a session id from the backend.
      let activeSid = sessionId
      if (!activeSid) {
        // We don't have a session yet — call /intent with empty session_id and
        // adopt the session_id it returns.
        setBusy(true)
        try {
          const probe = await sendIntent(text)
          activeSid = probe.session_id
          setSessionId(activeSid)
        } catch (e) {
          setBusy(false)
          // eslint-disable-next-line no-console
          console.error('intent (bootstrap) failed', e)
          setMessages((prev) =>
            prev.map((m) =>
              m.id === thinkingId
                ? {
                    id: m.id,
                    role: 'agent',
                    kind: 'text',
                    content: 'Sorry, I had trouble reaching the backend. Please try again.',
                  }
                : m,
            ),
          )
          return
        }
      }

      setBusy(true)
      try {
        // Animated status progression while we wait — each update reflects in
        // the thinking bubble as well as the topbar.
        setStatus('Searching merchants')
        setMessages((prev) =>
          prev.map((m) =>
            m.id === thinkingId && m.kind === 'thinking'
              ? { ...m, status: 'Searching merchants' }
              : m,
          ),
        )
        const timer1 = setTimeout(() => {
          setStatus('Pricing items')
          setMessages((prev) =>
            prev.map((m) =>
              m.id === thinkingId && m.kind === 'thinking'
                ? { ...m, status: 'Pricing items' }
                : m,
            ),
          )
        }, 700)
        const timer2 = setTimeout(() => {
          setStatus('Building cart')
          setMessages((prev) =>
            prev.map((m) =>
              m.id === thinkingId && m.kind === 'thinking'
                ? { ...m, status: 'Building cart' }
                : m,
            ),
          )
        }, 1300)

        const resp = await sendIntent(text, activeSid ?? undefined)
        clearTimeout(timer1)
        clearTimeout(timer2)

        // Replace the thinking bubble with the agent's natural language note.
        setMessages((prev) =>
          prev.map((m) =>
            m.id === thinkingId
              ? {
                  id: m.id,
                  role: 'agent',
                  kind: 'text',
                  content: resp.message || 'Here is what I found.',
                }
              : m,
          ),
        )

        // Merge with existing cart if any.
        const existing = cartMessageId
          ? (messages.find((m) => m.id === cartMessageId) as
              | Extract<ChatMessage, { kind: 'cart' }>
              | undefined)?.items ?? []
          : []
        const merged = mergeCartItems(existing, resp.cart)
        const total = computeCartTotals(merged)
        const note =
          existing.length > 0
            ? `Updated — added to your existing cart (${merged.length} item${
                merged.length === 1 ? '' : 's'
              }).`
            : resp.message || `Here is what I found (${merged.length} item${
                merged.length === 1 ? '' : 's'
              }).`

        if (cartMessageId) {
          // In-place update of the existing cart card.
          replaceCartMessage(cartMessageId, merged, total, note)
        } else {
          // Append a brand-new cart card.
          const id = newId()
          setCartMessageId(id)
          appendMessage({
            id,
            role: 'agent',
            kind: 'cart',
            items: merged,
            total_cents: total,
            agentNote: note,
          })
        }
        // Persist pending cart on backend so the next reload shows it.
        if (activeSid) {
          void persistPendingCart(activeSid, merged)
        }
      } catch (e) {
        // eslint-disable-next-line no-console
        console.error('intent failed', e)
        setMessages((prev) =>
          prev.map((m) =>
            m.id === thinkingId
              ? {
                  id: m.id,
                  role: 'agent',
                  kind: 'text',
                  content: 'Sorry, the request failed. Please try again.',
                }
              : m,
          ),
        )
      } finally {
        setBusy(false)
        setStatus('Thinking')
      }
    },
    [
      appendMessage,
      cartMessageId,
      messages,
      persistPendingCart,
      replaceCartMessage,
      sessionId,
    ],
  )

  // ---- Cart editing ----------------------------------------------------------

  const handleCartQtyChange = useCallback(
    (productId: string, variantId: string, nextQty: number) => {
      if (!cartMessageId) return
      const cartMsg = messages.find((m) => m.id === cartMessageId) as
        | Extract<ChatMessage, { kind: 'cart' }>
        | undefined
      if (!cartMsg) return
      const nextItems = cartMsg.items
        .map((it) =>
          it.product_id === productId && it.variant_id === variantId
            ? { ...it, quantity: Math.max(1, nextQty), total_cents: it.unit_cents * Math.max(1, nextQty) }
            : it,
        )
        // If user set qty to 0, drop the line.
        .filter((it) => it.quantity > 0)
      const total = computeCartTotals(nextItems)
      const note =
        nextItems.length === 0
          ? 'Your cart is empty.'
          : `${nextItems.length} item${nextItems.length === 1 ? '' : 's'} ready to check out.`
      replaceCartMessage(cartMessageId, nextItems, total, note)
      if (sessionId) {
        void persistPendingCart(sessionId, nextItems)
      }
    },
    [cartMessageId, messages, persistPendingCart, replaceCartMessage, sessionId],
  )

  const handleCartCancel = useCallback(() => {
    if (!cartMessageId) return
    replaceCartMessage(cartMessageId, [], 0, 'Cart cancelled.')
    setCartMessageId(null)
    if (sessionId) {
      void persistPendingCart(sessionId, [])
    }
  }, [cartMessageId, persistPendingCart, replaceCartMessage, sessionId])

  const handleCartCheckout = useCallback(async () => {
    if (!cartMessageId || !sessionId) return
    const cartMsg = messages.find((m) => m.id === cartMessageId) as
      | Extract<ChatMessage, { kind: 'cart' }>
      | undefined
    if (!cartMsg || cartMsg.items.length === 0) return
    setBusy(true)
    try {
      const resp = await confirmCart(cartMsg.items, sessionId)
      const id = newId()
      lastConfirmedIdRef.current = id
      const cm: ConfirmedMessage = {
        id,
        role: 'agent',
        kind: 'confirmed',
        parentOrderId: resp.parent_order_id,
        totalCents: resp.total_cents,
        itemCount: resp.item_count,
        merchantName: resp.merchant_name,
        shipments: resp.shipments,
        confirmedAt: Date.now() / 1000,
      }
      appendMessage(cm)
      // Clear the cart message visually and clear pending cart on the server.
      replaceCartMessage(cartMessageId, [], 0, 'Order placed.')
      setCartMessageId(null)
      void persistPendingCart(sessionId, [])
      void persistLastOrder(sessionId, {
        parentOrderId: resp.parent_order_id,
        totalCents: resp.total_cents,
        itemCount: resp.item_count,
        merchantName: resp.merchant_name,
        shipments: resp.shipments,
        confirmedAt: cm.confirmedAt,
      })
    } catch (e) {
      // eslint-disable-next-line no-console
      console.error('checkout failed', e)
      appendMessage({
        id: newId(),
        role: 'agent',
        kind: 'text',
        content: 'Checkout failed. Please try again.',
      })
    } finally {
      setBusy(false)
    }
  }, [
    appendMessage,
    cartMessageId,
    messages,
    persistLastOrder,
    persistPendingCart,
    replaceCartMessage,
    sessionId,
  ])

  // ---- Sidebar actions -------------------------------------------------------

  const handleSelectSession = useCallback(
    (sid: string) => {
      if (sid === sessionId) return
      void loadSession(sid)
    },
    [loadSession, sessionId],
  )

  const handleOpenOrder = useCallback((orderId: string) => {
    setOpenOrderId(orderId)
  }, [])

  // ---- Derived --------------------------------------------------------------

  const chatTitle = useMemo(() => {
    if (!sessionId) return 'New chat'
    const firstUser = messages.find((m) => m.kind === 'text' && m.role === 'user') as
      | Extract<ChatMessage, { kind: 'text' }>
      | undefined
    return firstUser?.content?.slice(0, 60) || `Session ${sessionId.slice(-6)}`
  }, [messages, sessionId])

  // ---- Mount: nothing to auto-load (a fresh tab starts in "New chat") -------

  // Best-effort scroll restoration on mount is not needed — empty chat works.

  return (
    <div className="app-shell">
      <Sidebar
        activeSessionId={sessionId}
        onSelectSession={handleSelectSession}
        onNewChat={startNewChat}
        onOpenOrder={handleOpenOrder}
      />
      <ChatWindow
        title={chatTitle}
        messages={messages}
        composerValue={composerValue}
        onComposerChange={setComposerValue}
        onSend={send}
        busy={busy}
        status={status}
        onCartQtyChange={handleCartQtyChange}
        onCartCheckout={handleCartCheckout}
        onCartCancel={handleCartCancel}
        onViewOrder={handleOpenOrder}
      />
      {openOrderId && (
        <OrderDetailsModal
          orderId={openOrderId}
          onClose={() => setOpenOrderId(null)}
        />
      )}
      {/* Inline keyframes for thinking dots / pulse — global to the app */}
      <style>{`
        @keyframes nh-pulse {
          0%, 100% { transform: scale(1); opacity: 0.55; }
          50% { transform: scale(1.35); opacity: 1; }
        }
      `}</style>
    </div>
  )
}
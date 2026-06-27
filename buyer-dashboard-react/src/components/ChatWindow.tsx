import { useEffect, useRef, type FormEvent, type KeyboardEvent } from 'react'
import {
  type ChatMessage as ChatMessageT,
  type CartMessage,
  type ConfirmedMessage,
  type ThinkingMessage,
} from '../types'
import { ChatMessage as TextBubble } from './ChatMessage'
import { ThinkingMessage as ThinkingBubble } from './ThinkingMessage'
import { CartMessage as CartBubble } from './CartMessage'
import { OrderConfirmedCard } from './OrderConfirmedCard'

interface ChatWindowProps {
  title: string
  messages: ChatMessageT[]
  composerValue: string
  onComposerChange: (v: string) => void
  onSend: (text: string) => void
  busy: boolean
  status: string
  // Cart editing
  onCartQtyChange: (productId: string, variantId: string, nextQty: number) => void
  onCartCheckout: () => void
  onCartCancel: () => void
  // Confirmation cards
  onViewOrder: (orderId: string) => void
}

export function ChatWindow({
  title,
  messages,
  composerValue,
  onComposerChange,
  onSend,
  busy,
  status,
  onCartQtyChange,
  onCartCheckout,
  onCartCancel,
  onViewOrder,
}: ChatWindowProps) {
  const streamRef = useRef<HTMLDivElement | null>(null)

  // Auto-scroll on new messages.
  useEffect(() => {
    const el = streamRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [messages.length, messages[messages.length - 1]?.id])

  const submit = () => {
    const v = composerValue.trim()
    if (!v || busy) return
    onSend(v)
    onComposerChange('')
  }

  const onFormSubmit = (e: FormEvent) => {
    e.preventDefault()
    submit()
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submit()
    }
  }

  const liveStatus = busy ? status : messages.length === 0 ? 'Ready' : 'Live'

  return (
    <main className="main">
      <div className="topbar">
        <div>
          <div className="topbar-title">{title || 'New chat'}</div>
          <div className="topbar-meta">NemoHermes buyer agent</div>
        </div>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            fontFamily: 'var(--font-mono)',
            fontSize: 12,
            color: busy ? 'var(--warning)' : 'var(--green)',
          }}
        >
          <span
            style={{
              width: 8,
              height: 8,
              borderRadius: 4,
              background: busy ? 'var(--warning)' : 'var(--green)',
              boxShadow: busy
                ? '0 0 8px rgba(245,165,36,0.4)'
                : '0 0 8px var(--green-glow)',
            }}
          />
          {liveStatus}
        </div>
      </div>

      <div className="chat-area">
        <div ref={streamRef} className="chat-stream">
          {messages.length === 0 ? (
            <EmptyState onSuggest={(s) => onSend(s)} disabled={busy} />
          ) : (
            messages.map((m) => (
              <RenderMessage
                key={m.id}
                message={m}
                busy={busy}
                onCartQtyChange={onCartQtyChange}
                onCartCheckout={onCartCheckout}
                onCartCancel={onCartCancel}
                onViewOrder={onViewOrder}
              />
            ))
          )}
        </div>

        <form className="composer" onSubmit={onFormSubmit}>
          <div className="composer-box">
            <textarea
              value={composerValue}
              onChange={(e) => onComposerChange(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder={
                busy
                  ? 'NemoHermes is thinking…'
                  : 'Tell me what you need, e.g. "5 apples and 2 burgers"'
              }
              disabled={busy}
              rows={1}
            />
            <button type="submit" disabled={busy || !composerValue.trim()}>
              Send
            </button>
          </div>
          <div className="composer-hint">Enter to send · Shift+Enter for newline</div>
        </form>
      </div>
    </main>
  )
}

function RenderMessage({
  message,
  busy,
  onCartQtyChange,
  onCartCheckout,
  onCartCancel,
  onViewOrder,
}: {
  message: ChatMessageT
  busy: boolean
  onCartQtyChange: (productId: string, variantId: string, nextQty: number) => void
  onCartCheckout: () => void
  onCartCancel: () => void
  onViewOrder: (orderId: string) => void
}) {
  switch (message.kind) {
    case 'text':
      return <TextBubble message={message} />
    case 'thinking':
      return <ThinkingBubble status={(message as ThinkingMessage).status} />
    case 'cart': {
      const c = message as CartMessage
      return (
        <CartBubble
          items={c.items}
          totalCents={c.total_cents}
          agentNote={c.agentNote}
          busy={busy}
          onQtyChange={onCartQtyChange}
          onCheckout={onCartCheckout}
          onCancel={onCartCancel}
        />
      )
    }
    case 'confirmed': {
      const cm = message as ConfirmedMessage
      return (
        <OrderConfirmedCard
          parentOrderId={cm.parentOrderId}
          totalCents={cm.totalCents}
          itemCount={cm.itemCount}
          merchantName={cm.merchantName}
          shipments={cm.shipments}
          onViewDetails={() => onViewOrder(cm.parentOrderId)}
        />
      )
    }
    default:
      return null
  }
}

function EmptyState({
  onSuggest,
  disabled,
}: {
  onSuggest: (s: string) => void
  disabled: boolean
}) {
  const suggestions = [
    'I want 2 burgers and 1 fish',
    '5 apples please',
    'Order 3 pineapples and a salmon',
    'I need breakfast: bread, eggs and milk',
  ]
  return (
    <div className="chat-empty">
      <h2>What can I get for you today?</h2>
      <p>
        Tell me what you want in natural language. I'll find items, prepare a cart, and
        place the order across the right merchants.
      </p>
      <div className="suggestion-grid">
        {suggestions.map((s) => (
          <button
            key={s}
            type="button"
            className="suggestion"
            onClick={() => !disabled && onSuggest(s)}
            disabled={disabled}
          >
            {s}
          </button>
        ))}
      </div>
    </div>
  )
}
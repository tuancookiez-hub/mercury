import { formatMoney, type CartItem, computeCartTotals } from '../types'

interface CartMessageProps {
  items: CartItem[]
  totalCents: number
  agentNote: string
  busy: boolean
  onQtyChange: (productId: string, variantId: string, nextQty: number) => void
  onCheckout: () => void
  onCancel: () => void
}

// The cart is rendered INSIDE the agent chat bubble. It is its own message in
// the timeline so the user can keep referring back to it after more text.
export function CartMessage({
  items,
  totalCents,
  agentNote,
  busy,
  onQtyChange,
  onCheckout,
  onCancel,
}: CartMessageProps) {
  const computed = computeCartTotals(items)
  const total = totalCents || computed
  return (
    <div className="message agent">
      <div className="avatar">NH</div>
      <div
        className="bubble"
        style={{
          padding: 0,
          overflow: 'hidden',
          minWidth: 360,
          maxWidth: 520,
        }}
      >
        <div style={{ padding: '12px 14px 10px', borderBottom: '1px solid var(--border)' }}>
          <div
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 16,
              fontWeight: 600,
              color: 'var(--text)',
              marginBottom: 4,
            }}
          >
            Your cart
          </div>
          {agentNote && (
            <div style={{ fontSize: 13, color: 'var(--text-dim)' }}>{agentNote}</div>
          )}
        </div>

        <ul
          style={{
            listStyle: 'none',
            margin: 0,
            padding: 0,
          }}
        >
          {items.map((it) => (
            <li
              key={`${it.product_id}::${it.variant_id}`}
              style={{
                display: 'grid',
                gridTemplateColumns: '1fr auto',
                gap: 10,
                padding: '12px 14px',
                borderBottom: '1px solid var(--border)',
              }}
            >
              <div style={{ minWidth: 0 }}>
                <div
                  style={{
                    fontSize: 14,
                    color: 'var(--text)',
                    fontWeight: 500,
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                  }}
                  title={it.name}
                >
                  {it.name}
                </div>
                <div
                  style={{
                    fontFamily: 'var(--font-mono)',
                    fontSize: 11,
                    color: 'var(--text-muted)',
                    marginTop: 4,
                  }}
                >
                  {formatMoney(it.unit_cents)} each · {it.merchant_id}
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 8 }}>
                  <QtyButton
                    onClick={() =>
                      onQtyChange(it.product_id, it.variant_id, Math.max(0, it.quantity - 1))
                    }
                    disabled={busy || it.quantity <= 1}
                    label="−"
                  />
                  <span
                    style={{
                      minWidth: 28,
                      textAlign: 'center',
                      fontFamily: 'var(--font-mono)',
                      fontSize: 13,
                      color: 'var(--text)',
                    }}
                  >
                    {it.quantity}
                  </span>
                  <QtyButton
                    onClick={() => onQtyChange(it.product_id, it.variant_id, it.quantity + 1)}
                    disabled={busy}
                    label="+"
                  />
                  <span
                    style={{
                      marginLeft: 8,
                      fontFamily: 'var(--font-mono)',
                      fontSize: 12,
                      color: 'var(--text-dim)',
                    }}
                  >
                    line {formatMoney(it.unit_cents * it.quantity)}
                  </span>
                </div>
              </div>
              <div
                style={{
                  fontFamily: 'var(--font-mono)',
                  fontSize: 13,
                  color: 'var(--text)',
                  alignSelf: 'center',
                  fontWeight: 600,
                }}
              >
                {formatMoney(it.unit_cents * it.quantity)}
              </div>
            </li>
          ))}
        </ul>

        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '12px 14px',
            borderBottom: '1px solid var(--border)',
            background: 'var(--bg-surface)',
          }}
        >
          <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--text-muted)' }}>
            {items.length} item{items.length === 1 ? '' : 's'}
          </span>
          <span
            style={{
              fontFamily: 'var(--font-mono)',
              fontSize: 15,
              color: 'var(--text)',
              fontWeight: 600,
            }}
          >
            Total {formatMoney(total)}
          </span>
        </div>

        <div
          style={{
            display: 'flex',
            gap: 8,
            padding: '10px 14px',
            background: 'var(--bg-surface)',
          }}
        >
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            style={{
              flex: '0 0 auto',
              background: 'transparent',
              color: 'var(--text-dim)',
              border: '1px solid var(--border)',
              padding: '8px 14px',
              borderRadius: 'var(--radius-sm)',
              fontSize: 13,
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onCheckout}
            disabled={busy || items.length === 0}
            style={{
              flex: 1,
              background: 'var(--green)',
              color: 'var(--bg-deep)',
              border: 'none',
              padding: '8px 14px',
              borderRadius: 'var(--radius-sm)',
              fontSize: 13,
              fontWeight: 600,
            }}
          >
            {busy ? 'Checking out…' : 'Checkout'}
          </button>
        </div>
      </div>
    </div>
  )
}

function QtyButton({
  onClick,
  disabled,
  label,
}: {
  onClick: () => void
  disabled?: boolean
  label: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        width: 26,
        height: 26,
        padding: 0,
        borderRadius: 6,
        border: '1px solid var(--border)',
        background: disabled ? 'var(--bg-card)' : 'var(--bg-surface)',
        color: disabled ? 'var(--text-muted)' : 'var(--text)',
        fontSize: 14,
        lineHeight: 1,
        fontWeight: 600,
      }}
    >
      {label}
    </button>
  )
}
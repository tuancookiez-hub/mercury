import { formatMoney, type Shipment } from '../types'

interface OrderConfirmedCardProps {
  parentOrderId: string
  totalCents: number
  itemCount: number
  merchantName: string
  shipments: Shipment[]
  onViewDetails: () => void
}

// Order confirmation card. Appears as its own message in the chat timeline,
// styled like an agent bubble. "View details" opens the modal overlay.
export function OrderConfirmedCard({
  parentOrderId,
  totalCents,
  itemCount,
  merchantName,
  shipments,
  onViewDetails,
}: OrderConfirmedCardProps) {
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
          borderColor: 'var(--green)',
          boxShadow: '0 0 0 1px var(--green-soft) inset',
        }}
      >
        <div
          style={{
            padding: '12px 14px',
            background: 'linear-gradient(180deg, var(--green-soft) 0%, transparent 100%)',
            borderBottom: '1px solid var(--border)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Check />
            <div
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: 16,
                fontWeight: 600,
                color: 'var(--text)',
              }}
            >
              Order confirmed
            </div>
          </div>
          <div
            style={{
              marginTop: 6,
              fontFamily: 'var(--font-mono)',
              fontSize: 12,
              color: 'var(--text-dim)',
            }}
          >
            {itemCount} item{itemCount === 1 ? '' : 's'} · {formatMoney(totalCents)}
            {merchantName && ` · ${merchantName}`}
          </div>
        </div>

        <div style={{ padding: '10px 14px' }}>
          {shipments.map((s) => (
            <div
              key={s.order_id}
              style={{
                padding: '8px 0',
                borderBottom: '1px dashed var(--border)',
              }}
            >
              <div
                style={{
                  fontFamily: 'var(--font-mono)',
                  fontSize: 11,
                  color: 'var(--text-muted)',
                  textTransform: 'uppercase',
                  letterSpacing: 1,
                  marginBottom: 4,
                }}
              >
                Shipment · {s.warehouse}
              </div>
              {s.items.map((it, idx) => (
                <div
                  key={idx}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    gap: 8,
                    fontSize: 13,
                    color: 'var(--text)',
                  }}
                >
                  <span>
                    {it.quantity} × {it.name}
                  </span>
                  <span
                    style={{ fontFamily: 'var(--font-mono)', color: 'var(--text-dim)' }}
                  >
                    {formatMoney(it.line_total_cents)}
                  </span>
                </div>
              ))}
            </div>
          ))}
        </div>

        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
            padding: '10px 14px',
            background: 'var(--bg-surface)',
            borderTop: '1px solid var(--border)',
          }}
        >
          <span
            style={{
              fontFamily: 'var(--font-mono)',
              fontSize: 11,
              color: 'var(--text-muted)',
            }}
            title={parentOrderId}
          >
            Order #{parentOrderId.slice(-10)}
          </span>
          <button
            type="button"
            onClick={onViewDetails}
            style={{
              background: 'var(--green)',
              color: 'var(--bg-deep)',
              border: 'none',
              padding: '6px 12px',
              borderRadius: 'var(--radius-sm)',
              fontSize: 12,
              fontWeight: 600,
            }}
          >
            View details
          </button>
        </div>
      </div>
    </div>
  )
}

function Check() {
  return (
    <span
      aria-hidden
      style={{
        width: 22,
        height: 22,
        borderRadius: 11,
        background: 'var(--green)',
        color: 'var(--bg-deep)',
        display: 'inline-grid',
        placeItems: 'center',
        fontSize: 13,
        fontWeight: 700,
      }}
    >
      ✓
    </span>
  )
}
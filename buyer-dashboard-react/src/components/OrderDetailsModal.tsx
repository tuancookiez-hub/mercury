import { useEffect, useState } from 'react'
import { getOrder, getOrderAudit } from '../api'
import { DarkVeil } from './DarkVeil'
import { formatMoney, type Order } from '../types'

interface OrderDetailsModalProps {
  orderId: string
  onClose: () => void
}

// The single modal overlay in the app. Shows the order summary, items table,
// payment info and a 5s audit-fetch timeout.
export function OrderDetailsModal({ orderId, onClose }: OrderDetailsModalProps) {
  const [order, setOrder] = useState<Order | null>(null)
  const [audit, setAudit] = useState<string>('')
  const [auditLoading, setAuditLoading] = useState(true)
  const [auditTimedOut, setAuditTimedOut] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setOrder(null)
    setError(null)
    setAudit('')
    setAuditLoading(true)
    setAuditTimedOut(false)
    getOrder(orderId)
      .then((o) => {
        if (!cancelled) setOrder(o)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(String(e))
      })
    return () => {
      cancelled = true
    }
  }, [orderId])

  // Audit fetch with a 5 second timeout. If it doesn't resolve, we mark the
  // section as timed-out and let the user retry / close.
  useEffect(() => {
    if (!order) return
    let cancelled = false
    setAuditLoading(true)
    setAuditTimedOut(false)
    const timer = setTimeout(() => {
      if (!cancelled) setAuditTimedOut(true)
    }, 5000)

    getOrderAudit(order.id)
      .then((text) => {
        if (cancelled) return
        setAudit(text)
        setAuditLoading(false)
      })
      .catch(() => {
        if (cancelled) return
        setAuditLoading(false)
      })

    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [order])

  // Close on ESC
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <>
      <DarkVeil show onClick={onClose} />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Order ${orderId}`}
        onClick={onClose}
        style={{
          position: 'fixed',
          inset: 0,
          zIndex: 1000,
          display: 'grid',
          placeItems: 'center',
          padding: 24,
        }}
      >
        <div
          onClick={(e) => e.stopPropagation()}
          style={{
            width: 'min(720px, 100%)',
            maxHeight: 'calc(100vh - 48px)',
            overflow: 'auto',
            background: 'var(--bg-surface)',
            border: '1px solid var(--border)',
            borderRadius: 'var(--radius-lg)',
            boxShadow: 'var(--shadow-card)',
          }}
        >
        <ModalHeader order={order} orderId={orderId} onClose={onClose} />

        {error && (
          <div
            style={{
              padding: 16,
              color: 'var(--danger)',
              fontFamily: 'var(--font-mono)',
              fontSize: 13,
            }}
          >
            Failed to load order: {error}
          </div>
        )}

        {!order && !error && (
          <div
            style={{
              padding: 24,
              color: 'var(--text-dim)',
              fontFamily: 'var(--font-mono)',
              fontSize: 13,
            }}
          >
            Loading order…
          </div>
        )}

        {order && (
          <div style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 18 }}>
            <Summary order={order} />

            {order.fulfillment_status && (
              <Section title="Fulfillment">
                <div
                  style={{
                    fontFamily: 'var(--font-mono)',
                    fontSize: 12,
                    color: 'var(--text-dim)',
                    textTransform: 'uppercase',
                    letterSpacing: 1,
                  }}
                >
                  Status: <span style={{ color: 'var(--green)' }}>{order.fulfillment_status}</span>
                  {order.warehouse && <> · Warehouse: {order.warehouse}</>}
                  {order.parent_order_id && (
                    <>
                      {' '}
                      · Parent: {order.parent_order_id.slice(-8)}
                    </>
                  )}
                </div>
              </Section>
            )}

            <Section title="Items">
              <table
                style={{
                  width: '100%',
                  borderCollapse: 'collapse',
                  fontSize: 13,
                }}
              >
                <thead>
                  <tr style={{ color: 'var(--text-muted)', textAlign: 'left' }}>
                    <Th>Item</Th>
                    <Th align="right">Qty</Th>
                    <Th align="right">Unit</Th>
                    <Th align="right">Total</Th>
                  </tr>
                </thead>
                <tbody>
                  {order.line_items.map((li) => (
                    <tr key={li.id} style={{ borderTop: '1px solid var(--border)' }}>
                      <Td>
                        <div style={{ color: 'var(--text)' }}>{li.description || li.name}</div>
                        <div
                          style={{
                            fontFamily: 'var(--font-mono)',
                            fontSize: 11,
                            color: 'var(--text-muted)',
                            marginTop: 2,
                          }}
                        >
                          {li.item.id}
                        </div>
                      </Td>
                      <Td align="right">{li.quantity}</Td>
                      <Td align="right">{formatMoney(li.unit_amount, order.currency)}</Td>
                      <Td align="right">
                        {formatMoney(
                          totalOf(li.totals),
                          order.currency,
                        )}
                      </Td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr style={{ borderTop: '1px solid var(--border-strong)' }}>
                    <Td colSpan={3} align="right">
                      <span style={{ color: 'var(--text-muted)' }}>Total</span>
                    </Td>
                    <Td align="right">
                      <span
                        style={{
                          fontFamily: 'var(--font-mono)',
                          fontSize: 14,
                          color: 'var(--text)',
                          fontWeight: 600,
                        }}
                      >
                        {formatMoney(order.total_amount, order.currency)}
                      </span>
                    </Td>
                  </tr>
                </tfoot>
              </table>
            </Section>

            {order.payment && (
              <Section title="Payment">
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: '140px 1fr',
                    rowGap: 6,
                    columnGap: 12,
                    fontSize: 13,
                  }}
                >
                  <Info label="Status" value={order.payment.status} />
                  <Info label="PSP" value={order.payment.psp} />
                  <Info label="Environment" value={order.payment.environment} />
                  <Info label="Method" value={order.payment.payment_method} />
                  <Info
                    label="Intent"
                    value={order.payment.stripe_payment_intent_id}
                    mono
                  />
                </div>
              </Section>
            )}

            <Section title="Audit report">
              {auditLoading && !auditTimedOut && (
                <div
                  style={{
                    color: 'var(--text-dim)',
                    fontFamily: 'var(--font-mono)',
                    fontSize: 12,
                  }}
                >
                  Loading audit (5s timeout)…
                </div>
              )}
              {auditTimedOut && (
                <div
                  style={{
                    color: 'var(--warning)',
                    fontFamily: 'var(--font-mono)',
                    fontSize: 12,
                  }}
                >
                  Audit report timed out after 5 seconds.
                </div>
              )}
              {!auditLoading && audit && (
                <pre
                  style={{
                    margin: 0,
                    padding: 12,
                    background: 'var(--bg-deep)',
                    border: '1px solid var(--border)',
                    borderRadius: 'var(--radius-sm)',
                    fontFamily: 'var(--font-mono)',
                    fontSize: 12,
                    color: 'var(--text-dim)',
                    overflowX: 'auto',
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                  }}
                >
                  {audit}
                </pre>
              )}
            </Section>
          </div>
        )}
      </div>
    </div>
    </>
  )
}

function ModalHeader({
  order,
  orderId,
  onClose,
}: {
  order: Order | null
  orderId: string
  onClose: () => void
}) {
  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: 12,
        padding: '14px 20px',
        borderBottom: '1px solid var(--border)',
      }}
    >
      <div>
        <div
          style={{
            fontFamily: 'var(--font-display)',
            fontSize: 18,
            fontWeight: 600,
            color: 'var(--text)',
          }}
        >
          Order details
        </div>
        <div
          style={{
            fontFamily: 'var(--font-mono)',
            fontSize: 12,
            color: 'var(--text-muted)',
            marginTop: 4,
          }}
        >
          #{orderId}
          {order && ` · ${order.status} · ${order.currency}`}
        </div>
      </div>
      <button
        type="button"
        onClick={onClose}
        aria-label="Close"
        style={{
          width: 32,
          height: 32,
          borderRadius: 8,
          background: 'transparent',
          border: '1px solid var(--border)',
          color: 'var(--text-dim)',
          fontSize: 16,
        }}
      >
        ✕
      </button>
    </div>
  )
}

function Summary({ order }: { order: Order }) {
  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(4, 1fr)',
        gap: 12,
      }}
    >
      <Stat label="Status" value={order.status} accent="var(--green)" />
      <Stat
        label="Items"
        value={String(order.line_items.reduce((acc, li) => acc + li.quantity, 0))}
      />
      <Stat label="Total" value={formatMoney(order.total_amount, order.currency)} />
      <Stat
        label="Created"
        value={new Date(order.created_at * 1000).toLocaleString()}
      />
    </div>
  )
}

function Stat({
  label,
  value,
  accent,
}: {
  label: string
  value: string
  accent?: string
}) {
  return (
    <div
      style={{
        background: 'var(--bg-card)',
        border: '1px solid var(--border)',
        borderRadius: 'var(--radius-sm)',
        padding: 10,
      }}
    >
      <div
        style={{
          fontFamily: 'var(--font-mono)',
          fontSize: 10,
          color: 'var(--text-muted)',
          textTransform: 'uppercase',
          letterSpacing: 1,
        }}
      >
        {label}
      </div>
      <div
        style={{
          fontFamily: 'var(--font-mono)',
          fontSize: 14,
          color: accent ?? 'var(--text)',
          marginTop: 4,
          fontWeight: 600,
          wordBreak: 'break-word',
        }}
      >
        {value}
      </div>
    </div>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h3
        style={{
          margin: '0 0 8px',
          fontFamily: 'var(--font-mono)',
          fontSize: 11,
          textTransform: 'uppercase',
          letterSpacing: 1.2,
          color: 'var(--text-muted)',
          fontWeight: 600,
        }}
      >
        {title}
      </h3>
      {children}
    </section>
  )
}

function Th({ children, align }: { children: React.ReactNode; align?: 'right' }) {
  return (
    <th
      style={{
        textAlign: align ?? 'left',
        fontWeight: 600,
        fontSize: 11,
        fontFamily: 'var(--font-mono)',
        textTransform: 'uppercase',
        letterSpacing: 1,
        padding: '6px 8px',
      }}
    >
      {children}
    </th>
  )
}

function Td({
  children,
  align,
  colSpan,
}: {
  children: React.ReactNode
  align?: 'right'
  colSpan?: number
}) {
  return (
    <td
      colSpan={colSpan}
      style={{
        textAlign: align ?? 'left',
        padding: '8px 8px',
        verticalAlign: 'top',
        fontFamily: 'var(--font-sans)',
      }}
    >
      {children}
    </td>
  )
}

function Info({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <>
      <div
        style={{
          color: 'var(--text-muted)',
          fontFamily: 'var(--font-mono)',
          fontSize: 11,
          textTransform: 'uppercase',
          letterSpacing: 1,
        }}
      >
        {label}
      </div>
      <div
        style={{
          color: 'var(--text)',
          fontFamily: mono ? 'var(--font-mono)' : 'var(--font-sans)',
          fontSize: 13,
          wordBreak: 'break-word',
        }}
      >
        {value}
      </div>
    </>
  )
}

function totalOf(
  totals: Array<{ type: string; amount: number }>,
): number {
  const t = totals.find((x) => x.type === 'total')
  return t ? t.amount : totals.reduce((acc, x) => acc + x.amount, 0)
}
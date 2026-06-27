import { useEffect, useMemo, useState } from 'react'
import { listOrders, listSessions } from '../api'
import { formatMoney, type Order, type SessionSummary } from '../types'

interface SidebarProps {
  activeSessionId: string | null
  onSelectSession: (id: string) => void
  onNewChat: () => void
  onOpenOrder: (orderId: string) => void
}

export function Sidebar({
  activeSessionId,
  onSelectSession,
  onNewChat,
  onOpenOrder,
}: SidebarProps) {
  const [sessions, setSessions] = useState<SessionSummary[]>([])
  const [orders, setOrders] = useState<Order[]>([])
  const [loading, setLoading] = useState(true)

  const refresh = async () => {
    try {
      const [s, o] = await Promise.all([listSessions(), listOrders()])
      setSessions(s)
      setOrders(o)
    } catch (err) {
      // eslint-disable-next-line no-console
      console.error('Sidebar refresh failed', err)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    refresh()
    // Refresh whenever the visible window regains focus so actions from
    // other tabs (or modal-close) stay in sync.
    const onFocus = () => refresh()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [])

  // Split sessions: top 6 are "Recent", the rest fall into "History".
  const { recent, history } = useMemo(() => {
    const sorted = [...sessions].sort((a, b) => b.updated_at - a.updated_at)
    return { recent: sorted.slice(0, 6), history: sorted.slice(6) }
  }, [sessions])

  return (
    <aside className="sidebar">
      <div className="sidebar-header">
        <div className="sidebar-logo">N</div>
        <div>
          <div className="sidebar-title">NemoHermes</div>
          <div className="sidebar-subtitle">Buyer Agent</div>
        </div>
      </div>

      <nav className="sidebar-nav">
        <button className="nav-item" onClick={onNewChat} type="button">
          <span className="dot" />
          <span>+ New chat</span>
        </button>

        {recent.length > 0 && (
          <>
            <div className="sidebar-section-label">Recent</div>
            {recent.map((s) => (
              <SessionNavItem
                key={s.id}
                session={s}
                active={s.id === activeSessionId}
                onClick={() => onSelectSession(s.id)}
              />
            ))}
          </>
        )}

        {history.length > 0 && (
          <>
            <div className="sidebar-section-label">History</div>
            {history.map((s) => (
              <SessionNavItem
                key={s.id}
                session={s}
                active={s.id === activeSessionId}
                onClick={() => onSelectSession(s.id)}
              />
            ))}
          </>
        )}

        <div className="sidebar-section-label">Activity</div>
        {loading && (
          <div style={{ padding: '6px 12px', fontSize: 12, color: 'var(--text-muted)' }}>
            Loading…
          </div>
        )}
        {!loading && orders.length === 0 && (
          <div style={{ padding: '6px 12px', fontSize: 12, color: 'var(--text-muted)' }}>
            No orders yet
          </div>
        )}
        {orders.map((o) => (
          <button
            key={o.id}
            className="nav-item"
            onClick={() => onOpenOrder(o.id)}
            type="button"
            title={`Open ${o.id}`}
          >
            <span className="dot" />
            <span style={{ flex: 1, minWidth: 0 }}>
              <div
                style={{
                  fontSize: 13,
                  color: 'var(--text)',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
              >
                Order <span style={{ color: 'var(--text-muted)' }}>· {o.id.slice(-6)}</span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                {formatMoney(o.total_amount, o.currency)} · {o.fulfillment_status ?? o.status}
              </div>
            </span>
          </button>
        ))}
      </nav>

      <div className="sidebar-footer">
        <span className="status-dot" />
        <span>Backend {orders.length ? 'live' : 'idle'} · {sessions.length} session{sessions.length === 1 ? '' : 's'}</span>
      </div>
    </aside>
  )
}

function SessionNavItem({
  session,
  active,
  onClick,
}: {
  session: SessionSummary
  active: boolean
  onClick: () => void
}) {
  return (
    <button
      className={`nav-item${active ? ' active' : ''}`}
      onClick={onClick}
      type="button"
      title={session.title}
    >
      <span className="dot" />
      <span
        style={{
          flex: 1,
          minWidth: 0,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {session.title || 'Untitled session'}
      </span>
      {session.order_ids.length > 0 && (
        <span
          style={{
            fontFamily: 'var(--font-mono)',
            fontSize: 10,
            color: active ? 'var(--green)' : 'var(--text-muted)',
            border: '1px solid var(--border)',
            padding: '1px 6px',
            borderRadius: 4,
          }}
        >
          {session.order_ids.length}
        </span>
      )}
    </button>
  )
}
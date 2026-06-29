// Reusable dark-veil overlay. Used behind modals and during global busy states.
// It dims the viewport, adds a soft blur, and optionally anchors a centered
// status card so the user knows the app is not frozen.

interface DarkVeilProps {
  show: boolean
  status?: string
  onClick?: () => void
}

export function DarkVeil({ show, status, onClick }: DarkVeilProps) {
  if (!show) return null
  return (
    <div
      role="presentation"
      onClick={onClick}
      style={{
        position: 'fixed',
        inset: 0,
        background:
          'radial-gradient(circle at 50% 30%, rgba(6, 20, 40, 0.62) 0%, rgba(3, 10, 22, 0.88) 100%)',
        backdropFilter: 'blur(5px)',
        zIndex: 900,
        animation: 'nh-veil-in 220ms ease-out',
        display: 'grid',
        placeItems: 'center',
      }}
    >
      {status && (
        <div
          style={{
            padding: '16px 24px',
            borderRadius: 'var(--radius-lg)',
            background: 'var(--bg-surface)',
            border: '1px solid var(--border)',
            boxShadow: 'var(--shadow-card)',
            display: 'flex',
            alignItems: 'center',
            gap: 12,
            fontFamily: 'var(--font-mono)',
            fontSize: 13,
            color: 'var(--text)',
          }}
        >
          <span className="nh-spinner" />
          {status}
        </div>
      )}
      <style>{`
        @keyframes nh-veil-in {
          from { opacity: 0; }
          to { opacity: 1; }
        }
        .nh-spinner {
          width: 14px;
          height: 14px;
          border: 2px solid var(--border);
          border-top-color: var(--green);
          border-radius: 50%;
          animation: nh-spin 0.8s linear infinite;
        }
        @keyframes nh-spin {
          to { transform: rotate(360deg); }
        }
      `}</style>
    </div>
  )
}

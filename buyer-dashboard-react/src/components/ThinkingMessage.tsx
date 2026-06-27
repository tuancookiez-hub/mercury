import { useEffect, useState } from 'react'

interface ThinkingMessageProps {
  status: string
}

// A row of pulsing dots next to a status line. The status text is updated by
// the parent (App) — here we only render the dots and keep the layout stable
// even if status changes rapidly.
export function ThinkingMessage({ status }: ThinkingMessageProps) {
  // Soft word-cycling inside the bubble so even a frozen status looks alive.
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 1200)
    return () => clearInterval(id)
  }, [])

  const suffixes = ['', '…', '…', '']
  const display = `${status || 'Thinking'}${suffixes[tick % suffixes.length]}`

  return (
    <div className="message agent">
      <div className="avatar">NH</div>
      <div className="bubble" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <span style={{ display: 'inline-flex', gap: 4 }} aria-hidden>
          <Dot delay={0} />
          <Dot delay={150} />
          <Dot delay={300} />
        </span>
        <span style={{ color: 'var(--text-dim)', fontSize: 13 }}>{display}</span>
      </div>
    </div>
  )
}

function Dot({ delay }: { delay: number }) {
  return (
    <span
      style={{
        width: 6,
        height: 6,
        borderRadius: '50%',
        background: 'var(--green)',
        boxShadow: '0 0 8px var(--green-glow)',
        animation: `nh-pulse 1.1s ease-in-out ${delay}ms infinite`,
        display: 'inline-block',
      }}
    />
  )
}
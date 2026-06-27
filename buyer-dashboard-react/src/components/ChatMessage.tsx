import type { TextMessage } from '../types'

interface ChatMessageProps {
  message: TextMessage
}

// Renders a single text bubble in the chat timeline.
// `role` is "user" or "agent" — the bubble alignment, color and avatar differ.
export function ChatMessage({ message }: ChatMessageProps) {
  const isUser = message.role === 'user'
  return (
    <div className={`message ${isUser ? 'user' : 'agent'}`}>
      <div className="avatar">{isUser ? 'You' : 'NH'}</div>
      <div className="bubble">
        {message.content.split('\n').map((line, idx) => (
          <div key={idx}>{line}</div>
        ))}
      </div>
    </div>
  )
}
// Shared TypeScript types for the buyer dashboard

export interface CartItem {
  product_id: string
  variant_id: string
  name: string
  unit_cents: number
  quantity: number
  total_cents: number
  merchant_id: string
}

export interface IntentResponse {
  success: boolean
  cart: CartItem[]
  total_cents: number
  message: string
  session_id: string
}

export interface ShipmentItem {
  name: string
  quantity: number
  unit_price_cents: number
  line_total_cents: number
}

export interface Shipment {
  warehouse: string
  order_id: string
  total_cents: number
  items: ShipmentItem[]
}

export interface ConfirmCartResponse {
  success: boolean
  parent_order_id: string
  child_order_ids: string[]
  order_count: number
  total_cents: number
  item_count: number
  merchant_name: string
  shipments: Shipment[]
  session_id: string
}

// Backend session record (from /api/sessions/:id)
export interface BackendSession {
  id: string
  title: string
  created_at: number
  updated_at: number
  order_ids: string[]
  metadata: {
    order_ids?: string[]
    cart?: CartItem[]
    last_order?: {
      parent_order_id: string
      child_order_ids: string[]
      total_cents: number
      item_count: number
      merchant_name: string
      shipments: Shipment[]
      confirmed_at: number
    }
  }
  messages: BackendMessage[]
}

export interface BackendMessage {
  role: 'user' | 'assistant'
  content: string
  tool_name?: string
  tool_args?: string
  order_id?: string
  created_at: number
}

export interface SessionSummary {
  id: string
  actor: string
  title: string
  created_at: number
  updated_at: number
  message_count: number
  order_ids: string[]
  metadata: Record<string, unknown>
}

// Order line item as returned by /api/order/:id
export interface OrderLineItem {
  id: string
  item: { id: string; variant_id: string }
  quantity: number
  name: string
  description?: string
  unit_amount: number
  totals: Array<{
    type: string
    display_text: string
    amount: number
  }>
}

export interface OrderPayment {
  status: string
  psp: string
  environment: string
  stripe_payment_intent_id: string
  payment_method: string
}

export interface Order {
  id: string
  checkout_session_id: string
  status: string
  total_amount: number
  currency: string
  line_items: OrderLineItem[]
  fulfillment_details?: Record<string, unknown>
  payment?: OrderPayment
  created_at: number
  audit_path?: string | null
  refund_id?: string | null
  refunded_at?: number | null
  parent_order_id?: string | null
  warehouse?: string | null
  fulfillment_status?: string
  child_orders?: Order[]
}

// In-app chat message types
// We render four kinds of messages in the chat timeline:
//   - text: regular text bubble (user or agent)
//   - thinking: animated "thinking" placeholder while we wait for /intent
//   - cart: inline cart rendered INSIDE the agent bubble (or as its own message)
//   - confirmed: order confirmation card with View details

export type ChatMessageKind = 'text' | 'thinking' | 'cart' | 'confirmed'

export interface BaseMessage {
  id: string
  role: 'user' | 'agent'
  kind: ChatMessageKind
}

export interface TextMessage extends BaseMessage {
  kind: 'text'
  content: string
}

export interface ThinkingMessage extends BaseMessage {
  kind: 'thinking'
  status: string
}

export interface CartMessage extends BaseMessage {
  kind: 'cart'
  items: CartItem[]
  agentNote: string
  total_cents: number
}

export interface ConfirmedMessage extends BaseMessage {
  kind: 'confirmed'
  parentOrderId: string
  totalCents: number
  itemCount: number
  merchantName: string
  shipments: Shipment[]
  confirmedAt: number
}

export type ChatMessage = TextMessage | ThinkingMessage | CartMessage | ConfirmedMessage

// Helpers ---------------------------------------------------------------------

export function computeCartTotals(items: CartItem[]): number {
  return items.reduce((acc, it) => acc + it.unit_cents * it.quantity, 0)
}

export function mergeCartItems(existing: CartItem[], incoming: CartItem[]): CartItem[] {
  // Match by product_id + variant_id; merge quantities.
  const map = new Map<string, CartItem>()
  for (const it of existing) {
    map.set(cartKey(it), { ...it, total_cents: it.unit_cents * it.quantity })
  }
  for (const inc of incoming) {
    const key = cartKey(inc)
    const cur = map.get(key)
    if (cur) {
      const q = cur.quantity + inc.quantity
      map.set(key, {
        ...cur,
        quantity: q,
        total_cents: cur.unit_cents * q,
      })
    } else {
      map.set(key, {
        ...inc,
        total_cents: inc.unit_cents * inc.quantity,
      })
    }
  }
  return Array.from(map.values())
}

export function cartKey(it: { product_id: string; variant_id: string }): string {
  return `${it.product_id}::${it.variant_id}`
}

export function formatMoney(cents: number, currency = 'MYR'): string {
  const value = cents / 100
  return `${currency} ${value.toFixed(2)}`
}
// Thin client for the buyer-dashboard backend (proxied via Vite to :8095).
// All endpoints are under /api/* so the same client works in dev and in any
// future production deploy where the proxy is preserved.

import type {
  BackendSession,
  ConfirmCartResponse,
  IntentResponse,
  Order,
  SessionSummary,
} from './types'

const BASE = '/api'

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${url}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(`HTTP ${res.status} ${url}: ${text || res.statusText}`)
  }
  return (await res.json()) as T
}

export async function sendIntent(
  query: string,
  sessionId?: string,
): Promise<IntentResponse> {
  return jsonFetch<IntentResponse>('/intent', {
    method: 'POST',
    body: JSON.stringify({ query, session_id: sessionId ?? '' }),
  })
}

export async function confirmCart(
  cart: IntentResponse['cart'],
  sessionId: string,
): Promise<ConfirmCartResponse> {
  return jsonFetch<ConfirmCartResponse>('/confirm_cart', {
    method: 'POST',
    body: JSON.stringify({ cart, session_id: sessionId }),
  })
}

export async function listSessions(): Promise<SessionSummary[]> {
  const data = await jsonFetch<{ sessions: SessionSummary[] }>('/sessions')
  return data.sessions ?? []
}

export async function getSession(id: string): Promise<BackendSession> {
  return jsonFetch<BackendSession>(`/sessions/${id}`)
}

export async function patchSession(
  id: string,
  metadataPatch: Record<string, unknown>,
): Promise<BackendSession> {
  return jsonFetch<BackendSession>(`/sessions/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ metadata_patch: metadataPatch }),
  })
}

export async function listOrders(): Promise<Order[]> {
  const data = await jsonFetch<{ orders: Order[] }>('/orders')
  return data.orders ?? []
}

export async function getOrder(id: string): Promise<Order> {
  const data = await jsonFetch<{ order: Order }>(`/order/${id}`)
  return data.order
}

export async function getOrderAudit(id: string): Promise<string> {
  try {
    const data = await jsonFetch<{ audit?: string }>(`/order/${id}/audit`)
    return data.audit ?? ''
  } catch {
    return ''
  }
}
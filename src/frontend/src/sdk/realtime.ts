/**
 * Authenticated WebSocket helpers for `@aiui/sdk` and `chat-engine`.
 *
 * Browsers cannot attach `Authorization: Bearer` headers to a WebSocket
 * handshake, so PraisonAIUI exchanges the stored session token (or session
 * cookie) for a single-use 60 s ticket via `POST /api/auth/ws-ticket` and
 * passes `?ticket=` on the same-origin handshake URL.
 */

import { useCallback, useEffect, useState } from 'react'

/** Same key as dashboard.js ONBOARD_TOKEN_KEY and the shell's auth fetch. */
export const TOKEN_STORAGE_KEY = 'aiui_gateway_token'

export const WS_TICKET_URL = '/api/auth/ws-ticket'

function storedToken(): string {
  try {
    return globalThis.sessionStorage?.getItem(TOKEN_STORAGE_KEY) || ''
  } catch {
    return ''
  }
}

/**
 * Exchange the active session's credentials for a single-use 60 s WebSocket
 * ticket (`POST /api/auth/ws-ticket`). Returns `null` when the server does not
 * expose the ticket endpoint or refuses the request.
 */
export async function getWsTicket(): Promise<string | null> {
  const token = storedToken()
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  try {
    const res = await globalThis.fetch(WS_TICKET_URL, {
      method: 'POST',
      headers,
      credentials: 'same-origin',
    })
    if (!res.ok) return null
    const data = (await res.json()) as { ticket?: unknown }
    return typeof data.ticket === 'string' && data.ticket ? data.ticket : null
  } catch {
    return null
  }
}

/**
 * Internal chat-transport helper (backwards-compatible with older servers
 * without `/api/auth/ws-ticket`). Not exported from `@aiui/sdk`: new plugins
 * use `openWebSocket()`, which sends only single-use tickets (R8).
 */
export async function wsAuthQuery(fetchImpl: typeof fetch = globalThis.fetch): Promise<string> {
  const token = storedToken()
  if (!token) return ''
  try {
    const res = await fetchImpl(WS_TICKET_URL, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      credentials: 'same-origin',
    })
    if (res.ok) {
      const data = (await res.json()) as { ticket?: unknown }
      if (typeof data.ticket === 'string' && data.ticket) return `?ticket=${encodeURIComponent(data.ticket)}`
    } else if (res.status !== 404 && res.status !== 405) {
      return '' // the token was refused: the handshake fails the same way
    }
  } catch {
    /* network trouble: the handshake will fail and retry */
  }
  return `?token=${encodeURIComponent(token)}`
}

function resolveWsTarget(path: string): { url: string; sameOrigin: boolean } {
  const loc = globalThis.location
  const defaultScheme = loc?.protocol === 'https:' ? 'wss:' : 'ws:'
  const defaultHost = loc?.host || '127.0.0.1'
  const base = `${defaultScheme}//${defaultHost}`

  if (/^(?:wss?:)?\/\//i.test(path)) {
    try {
      const parsed = new URL(path, base)
      const sameOrigin = Boolean(loc?.host) && parsed.host === loc.host && parsed.protocol === defaultScheme
      return { url: parsed.toString(), sameOrigin }
    } catch {
      return { url: path, sameOrigin: false }
    }
  }

  const normalized = path.startsWith('/') ? path : `/${path}`
  return { url: `${base}${normalized}`, sameOrigin: true }
}

function appendQuery(url: string, query: string): string {
  if (!query) return url
  const raw = query.startsWith('?') ? query.slice(1) : query
  return `${url}${url.includes('?') ? '&' : '?'}${raw}`
}

/**
 * Open an authenticated WebSocket to a same-origin path (e.g.
 * `'/api/plugins/my-plugin/ws/events'`). Exchanges any stored gateway token for
 * a single-use ticket (`?ticket=`) before opening; never places a long-lived
 * token in the URL and never attaches credentials to a cross-origin URL (R8).
 */
export async function openWebSocket(path: string, protocols?: string | string[]): Promise<WebSocket> {
  const { url, sameOrigin } = resolveWsTarget(path)
  let auth = ''
  if (sameOrigin && storedToken()) {
    const ticket = await getWsTicket()
    if (ticket) auth = `?ticket=${encodeURIComponent(ticket)}`
  }
  const target = appendQuery(url, auth)
  const Ctor = globalThis.WebSocket
  return protocols !== undefined ? new Ctor(target, protocols) : new Ctor(target)
}

export type WebSocketStatus = 'connecting' | 'open' | 'closed'

export interface UseWebSocketOptions {
  /** Set false to close and stay disconnected (default true). */
  enabled?: boolean
  /** Automatically reconnect with exponential backoff on unexpected close (default true). */
  reconnect?: boolean
  /** Initial reconnect delay in ms (default 1000). */
  reconnectDelayMs?: number
  /** Cap for exponential reconnect backoff in ms (default 30000). */
  maxReconnectDelayMs?: number
  /** Optional WebSocket subprotocols. */
  protocols?: string | string[]
  /** Called for every incoming MessageEvent. */
  onMessage?: (event: MessageEvent) => void
  /** Called with JSON-decoded payload for text frames (malformed JSON is ignored). */
  onJson?: (data: unknown) => void
  /** Called when the WebSocket transitions to open. */
  onOpen?: (socket: WebSocket) => void
  /** Called when the WebSocket closes. */
  onClose?: (event: CloseEvent) => void
}

export interface UseWebSocketResult {
  readonly status: WebSocketStatus
  readonly connected: boolean
  /** Send a raw payload if the socket is open; returns true when sent. */
  readonly send: (data: string | ArrayBufferLike | Blob | ArrayBufferView) => boolean
  /** JSON-encode and send a payload if the socket is open; returns true when sent. */
  readonly sendJson: (payload: unknown) => boolean
  /** Close any current socket and immediately open a fresh authenticated connection. */
  readonly reconnect: () => void
}

export interface WebSocketControllerEnv {
  open: (path: string, protocols?: string | string[]) => Promise<WebSocket>
  setTimeout: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>
  clearTimeout: (id: ReturnType<typeof setTimeout> | undefined) => void
}

const defaultWsEnv: WebSocketControllerEnv = {
  open: openWebSocket,
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (id) => {
    if (id !== undefined) globalThis.clearTimeout(id)
  },
}

export interface WebSocketControllerConfig {
  path: string | null | undefined
  enabled: boolean
  reconnect: boolean
  reconnectDelayMs: number
  maxReconnectDelayMs: number
  protocols?: string | string[]
  onStatus: (next: WebSocketStatus) => void
  onMessage?: (event: MessageEvent) => void
  onJson?: (data: unknown) => void
  onOpen?: (socket: WebSocket) => void
  onClose?: (event: CloseEvent) => void
}

export interface WebSocketController {
  updateConfig: (next: WebSocketControllerConfig) => void
  connect: () => void
  close: () => void
  reconnect: () => void
  send: (data: string | ArrayBufferLike | Blob | ArrayBufferView) => boolean
  sendJson: (payload: unknown) => boolean
}

/** Pure, testable authenticated WebSocket lifecycle controller backing `useWebSocket`. */
export function createWebSocketController(
  initial: WebSocketControllerConfig,
  env: WebSocketControllerEnv = defaultWsEnv,
): WebSocketController {
  let cfg: WebSocketControllerConfig = { ...initial }
  let socket: WebSocket | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
  let attempt = 0
  let closed = true
  let gen = 0

  const clearTimer = () => {
    env.clearTimeout(timer)
    timer = undefined
  }

  const teardownSocket = () => {
    const cur = socket
    socket = null
    if (cur) {
      try {
        cur.close()
      } catch {
        // Ignore already-closed sockets.
      }
    }
  }

  const scheduleReconnect = (myGen: number) => {
    if (closed || myGen !== gen || !cfg.enabled || !cfg.reconnect || !cfg.path) return
    const base = Math.max(200, cfg.reconnectDelayMs)
    const cap = Math.max(base, cfg.maxReconnectDelayMs)
    const delay = Math.min(cap, base * 2 ** Math.min(attempt, 10))
    attempt += 1
    clearTimer()
    timer = env.setTimeout(() => {
      if (!closed && myGen === gen) void openNow(myGen)
    }, delay)
  }

  const openNow = async (myGen: number) => {
    if (closed || myGen !== gen || !cfg.enabled || !cfg.path) {
      cfg.onStatus('closed')
      return
    }
    cfg.onStatus('connecting')
    let ws: WebSocket
    try {
      ws = await env.open(cfg.path, cfg.protocols)
    } catch {
      if (closed || myGen !== gen) return
      cfg.onStatus('closed')
      scheduleReconnect(myGen)
      return
    }
    if (closed || myGen !== gen) {
      try {
        ws.close()
      } catch {
        // Ignore close error on superseded socket.
      }
      return
    }
    socket = ws
    const onOpen = () => {
      if (closed || myGen !== gen || socket !== ws) return
      attempt = 0
      cfg.onStatus('open')
      cfg.onOpen?.(ws)
    }
    const onMessage = (ev: Event) => {
      if (closed || myGen !== gen || socket !== ws) return
      const msgEv = ev as MessageEvent
      cfg.onMessage?.(msgEv)
      if (cfg.onJson) {
        try {
          cfg.onJson(JSON.parse(String(msgEv.data)))
        } catch {
          // Ignore non-JSON frames.
        }
      }
    }
    const onClose = (ev: Event) => {
      if (socket === ws) socket = null
      if (closed || myGen !== gen) return
      cfg.onStatus('closed')
      cfg.onClose?.(ev as CloseEvent)
      scheduleReconnect(myGen)
    }
    ws.addEventListener('open', onOpen)
    ws.addEventListener('message', onMessage)
    ws.addEventListener('close', onClose)
    // Handle sockets that are already open synchronously (e.g. test fakes).
    if (ws.readyState === 1) onOpen()
  }

  const connect = () => {
    closed = false
    clearTimer()
    teardownSocket()
    attempt = 0
    const myGen = ++gen
    void openNow(myGen)
  }

  const close = () => {
    closed = true
    gen += 1
    clearTimer()
    teardownSocket()
    cfg.onStatus('closed')
  }

  const send = (data: string | ArrayBufferLike | Blob | ArrayBufferView): boolean => {
    if (!socket || socket.readyState !== 1) return false
    try {
      socket.send(data)
      return true
    } catch {
      return false
    }
  }

  const sendJson = (payload: unknown): boolean => send(JSON.stringify(payload))

  return {
    updateConfig: (next) => {
      cfg = { ...next }
    },
    connect,
    close,
    reconnect: connect,
    send,
    sendJson,
  }
}

/**
 * React hook for an authenticated, auto-reconnecting same-origin WebSocket.
 *
 * Exchanges a fresh single-use ticket (`openWebSocket`) on every connect and
 * reconnect, cancels stale handshakes on unmount/path change, and exposes
 * `status`, `connected`, `send`, `sendJson`, and `reconnect`.
 */
export function useWebSocket(
  path: string | null | undefined,
  options: UseWebSocketOptions = {},
): UseWebSocketResult {
  const enabled = (options.enabled ?? true) && Boolean(path)
  const reconnectEnabled = options.reconnect ?? true
  const reconnectDelayMs = options.reconnectDelayMs ?? 1_000
  const maxReconnectDelayMs = options.maxReconnectDelayMs ?? 30_000
  const protocols = options.protocols
  const protocolsKey = Array.isArray(protocols) ? protocols.join(',') : (protocols ?? '')

  const [status, setStatus] = useState<WebSocketStatus>(() => (enabled ? 'connecting' : 'closed'))
  const [ctrl] = useState<WebSocketController>(() =>
    createWebSocketController({
      path,
      enabled,
      reconnect: reconnectEnabled,
      reconnectDelayMs,
      maxReconnectDelayMs,
      protocols,
      onStatus: setStatus,
      onMessage: options.onMessage,
      onJson: options.onJson,
      onOpen: options.onOpen,
      onClose: options.onClose,
    }),
  )

  useEffect(() => {
    ctrl.updateConfig({
      path,
      enabled,
      reconnect: reconnectEnabled,
      reconnectDelayMs,
      maxReconnectDelayMs,
      protocols,
      onStatus: setStatus,
      onMessage: options.onMessage,
      onJson: options.onJson,
      onOpen: options.onOpen,
      onClose: options.onClose,
    })
  }, [
    ctrl,
    path,
    enabled,
    reconnectEnabled,
    reconnectDelayMs,
    maxReconnectDelayMs,
    protocols,
    options.onMessage,
    options.onJson,
    options.onOpen,
    options.onClose,
  ])

  useEffect(() => {
    if (!enabled) {
      ctrl.close()
      return
    }
    ctrl.connect()
    return () => ctrl.close()
  }, [ctrl, path, enabled, protocolsKey])

  const send = useCallback(
    (data: string | ArrayBufferLike | Blob | ArrayBufferView) => ctrl.send(data),
    [ctrl],
  )
  const sendJson = useCallback((payload: unknown) => ctrl.sendJson(payload), [ctrl])
  const reconnect = useCallback(() => ctrl.reconnect(), [ctrl])

  return {
    status,
    connected: status === 'open',
    send,
    sendJson,
    reconnect,
  }
}

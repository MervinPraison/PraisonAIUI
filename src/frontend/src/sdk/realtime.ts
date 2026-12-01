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
  /**
   * Optional query parameter name (e.g. `'after_seq'`) updated automatically
   * from incoming JSON frames so reconnects resume without missing events
   * (feature `'ws-cursor'`).
   */
  cursorParam?: string
  /** Optional cursor extractor for `cursorParam`; defaults to reading numeric `data.seq`. */
  getSeq?: (data: unknown) => number | undefined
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
  cursorParam?: string
  getSeq?: (data: unknown) => number | undefined
}

function withQueryParam(path: string, key: string, value: string): string {
  const qIdx = path.indexOf('?')
  const base = qIdx === -1 ? path : path.slice(0, qIdx)
  const params = new URLSearchParams(qIdx === -1 ? '' : path.slice(qIdx + 1))
  params.set(key, value)
  return `${base}?${params.toString()}`
}

function extractSeq(data: unknown, custom?: (d: unknown) => number | undefined): number | undefined {
  if (custom) return custom(data)
  if (data && typeof data === 'object' && 'seq' in data) {
    const n = (data as { seq?: unknown }).seq
    if (typeof n === 'number' && Number.isFinite(n)) return n
  }
  return undefined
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
  let lastSeq = 0
  let lastPath = initial.path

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
    const targetPath =
      cfg.cursorParam && lastSeq > 0 ? withQueryParam(cfg.path, cfg.cursorParam, String(lastSeq)) : cfg.path
    let ws: WebSocket
    try {
      ws = await env.open(targetPath, cfg.protocols)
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
      if (cfg.onJson || cfg.cursorParam) {
        try {
          const parsed = JSON.parse(String(msgEv.data))
          if (cfg.cursorParam) {
            const seq = extractSeq(parsed, cfg.getSeq)
            if (seq !== undefined && seq > lastSeq) lastSeq = seq
          }
          cfg.onJson?.(parsed)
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
      if (next.path !== lastPath) {
        lastPath = next.path
        lastSeq = 0
      }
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
      cursorParam: options.cursorParam,
      getSeq: options.getSeq,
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
      cursorParam: options.cursorParam,
      getSeq: options.getSeq,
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
    options.cursorParam,
    options.getSeq,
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

export interface RemoteControlFrame {
  readonly seq?: number
  readonly namespace: string
  readonly action?: string
  readonly payload: Record<string, unknown>
  /** Server epoch seconds. */
  readonly timestamp?: number
}

export interface UseRemoteControlOptions {
  /** Set false to pause listening (default true). */
  enabled?: boolean
  /** Override WebSocket endpoint (default `'/ws/ui/control'`). */
  path?: string
}

/**
 * Subscribe to shell-wide `ui.control` remote-control frames for a plugin
 * namespace (feature `'remote-control'`), allowing CLI/MCP clients to drive the
 * live open browser UI.
 */
export function useRemoteControl(
  namespace: string,
  handler: (payload: Record<string, unknown>, frame: RemoteControlFrame) => void,
  options: UseRemoteControlOptions = {},
): UseWebSocketResult {
  const onJson = useCallback(
    (raw: unknown) => {
      if (!raw || typeof raw !== 'object') return
      const obj = raw as Record<string, unknown>
      const ns = typeof obj.namespace === 'string' ? obj.namespace : ''
      if (!ns || (ns !== namespace && ns !== '*')) return
      const payload =
        obj.payload && typeof obj.payload === 'object' ? (obj.payload as Record<string, unknown>) : {}
      handler(payload, {
        seq: typeof obj.seq === 'number' ? obj.seq : undefined,
        namespace: ns,
        action: typeof obj.action === 'string' ? obj.action : undefined,
        payload,
        timestamp: typeof obj.timestamp === 'number' ? obj.timestamp : undefined,
      })
    },
    [namespace, handler],
  )
  return useWebSocket(options.path ?? '/ws/ui/control', {
    enabled: options.enabled ?? true,
    cursorParam: 'after_seq',
    onJson,
  })
}

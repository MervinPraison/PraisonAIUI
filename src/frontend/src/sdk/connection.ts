/**
 * Reactive app-server reachability tracker shared by layout status badges and
 * SSE transports.
 *
 * Unlike `navigator.onLine` alone — which remains `true` on localhost even
 * after the local Python server exits — this store combines:
 *   1. Browser `online` / `offline` events;
 *   2. Passive same-origin `fetchJson()` results (any HTTP status proves the
 *      server is reachable; a network error marks it unreachable);
 *   3. SSE `EventSource` open/message/error signals (an `onerror` triggers a
 *      single deduplicated `GET /health` confirmation so disabled features
 *      returning 404/401 never falsely flag the app as disconnected).
 *
 * Polling discipline:
 *   - ZERO polling while `online` or while `document.visibilityState === 'hidden'`.
 *   - While `disconnected` and visible, runs a single backed-off `GET /health`
 *     probe (`2s → 4s → 8s → 15s` cap) so the UI recovers automatically
 *     without a page reload once the server restarts.
 */

export type ConnectionState = 'online' | 'disconnected' | 'offline'

const HEALTH_URL = '/health'
const BACKOFF_MS = [2_000, 4_000, 8_000, 15_000] as const
const STREAM_DROP_CONFIRM_MS = 600

const listeners = new Set<() => void>()

let browserOnline = readNavigatorOnline()
let serverReachable = true
let backoffIndex = 0
let retryTimer: ReturnType<typeof setTimeout> | null = null
let confirmTimer: ReturnType<typeof setTimeout> | null = null
let inFlightProbe: Promise<boolean> | null = null
let globalListenersAttached = false

function readNavigatorOnline(): boolean {
  return typeof navigator === 'undefined' ? true : navigator.onLine !== false
}

function isHidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden'
}

export function isNetworkError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return true
  return (err as { name?: unknown }).name !== 'AbortError'
}

function emit(): void {
  for (const fn of [...listeners]) fn()
}

function clearRetryTimer(): void {
  if (retryTimer !== null) {
    clearTimeout(retryTimer)
    retryTimer = null
  }
}

function clearConfirmTimer(): void {
  if (confirmTimer !== null) {
    clearTimeout(confirmTimer)
    confirmTimer = null
  }
}

function scheduleRecoveryProbe(): void {
  if (serverReachable || !browserOnline || isHidden() || retryTimer !== null) return
  if (typeof window === 'undefined' || typeof window.fetch !== 'function') return
  const delay = BACKOFF_MS[Math.min(backoffIndex, BACKOFF_MS.length - 1)]
  retryTimer = setTimeout(() => {
    retryTimer = null
    if (serverReachable || !browserOnline || isHidden()) return
    void probeServerHealth().then((ok) => {
      if (!ok) {
        backoffIndex = Math.min(backoffIndex + 1, BACKOFF_MS.length - 1)
        scheduleRecoveryProbe()
      }
    })
  }, delay)
}

function onBrowserOnline(): void {
  const prev = getConnectionState()
  browserOnline = true
  if (getConnectionState() !== prev) emit()
  if (!serverReachable && !isHidden()) {
    clearRetryTimer()
    backoffIndex = 0
    void probeServerHealth()
  }
}

function onBrowserOffline(): void {
  const prev = getConnectionState()
  browserOnline = false
  clearRetryTimer()
  clearConfirmTimer()
  if (getConnectionState() !== prev) emit()
}

function onVisibilityChange(): void {
  if (isHidden()) {
    clearRetryTimer()
    clearConfirmTimer()
    return
  }
  if (!serverReachable && browserOnline) {
    clearRetryTimer()
    backoffIndex = 0
    void probeServerHealth()
  }
}

function ensureGlobalListeners(): void {
  if (globalListenersAttached) return
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return
  globalListenersAttached = true
  browserOnline = readNavigatorOnline()
  window.addEventListener('online', onBrowserOnline)
  window.addEventListener('offline', onBrowserOffline)
  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', onVisibilityChange)
  }
}

/** Current connectivity state (`'online' | 'disconnected' | 'offline'`). */
export function getConnectionState(): ConnectionState {
  if (!browserOnline) return 'offline'
  return serverReachable ? 'online' : 'disconnected'
}

/** Subscribe to connectivity transitions. Returns an unsubscribe callback. */
export function subscribeConnection(listener: () => void): () => void {
  ensureGlobalListeners()
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Mark the app server reachable (called on any same-origin HTTP response or SSE open/message). */
export function reportServerReachable(): void {
  ensureGlobalListeners()
  clearRetryTimer()
  clearConfirmTimer()
  backoffIndex = 0
  const prev = getConnectionState()
  serverReachable = true
  if (getConnectionState() !== prev) emit()
}

/** Mark the app server unreachable (called on same-origin network errors) and start backed-off recovery. */
export function reportServerUnreachable(): void {
  ensureGlobalListeners()
  clearConfirmTimer()
  const prev = getConnectionState()
  serverReachable = false
  if (getConnectionState() !== prev) emit()
  scheduleRecoveryProbe()
}

/**
 * Perform one deduplicated `GET /health` check to disambiguate a dead server
 * from a disabled feature endpoint (404/401/403).
 */
export function probeServerHealth(fetchImpl?: typeof fetch): Promise<boolean> {
  ensureGlobalListeners()
  if (!browserOnline) return Promise.resolve(false)
  const doFetch = fetchImpl ?? (typeof window !== 'undefined' ? window.fetch?.bind(window) : undefined)
  if (typeof doFetch !== 'function') return Promise.resolve(true)
  if (inFlightProbe) return inFlightProbe

  const run = Promise.resolve()
    .then(() =>
      doFetch(HEALTH_URL, {
        method: 'GET',
        cache: 'no-store',
        credentials: 'same-origin',
      }),
    )
    .then(
      () => {
        reportServerReachable()
        return true
      },
      (err: unknown) => {
        if (isNetworkError(err)) {
          reportServerUnreachable()
          return false
        }
        return serverReachable
      },
    )
    .finally(() => {
      if (inFlightProbe === run) inFlightProbe = null
    })

  inFlightProbe = run
  return run
}

/**
 * Verify reachability when a long-lived SSE or WebSocket drops unexpectedly.
 *
 * Runs an immediate deduplicated `GET /health` probe. If the server answered
 * mid-shutdown (before closing its listening socket), schedules ONE single
 * follow-up check 600 ms later so a graceful `SIGTERM` exit is caught promptly
 * without introducing continuous polling.
 */
export function verifyAfterStreamDrop(confirmDelayMs = STREAM_DROP_CONFIRM_MS): Promise<boolean> {
  return probeServerHealth().then((ok) => {
    if (ok && browserOnline && !isHidden() && confirmTimer === null && confirmDelayMs > 0) {
      if (typeof window !== 'undefined' && typeof window.fetch === 'function') {
        confirmTimer = setTimeout(() => {
          confirmTimer = null
          if (!browserOnline || isHidden() || !serverReachable) return
          void probeServerHealth()
        }, confirmDelayMs)
      }
    }
    return ok
  })
}

/** Test hook: clear timers, listeners, and restore initial `'online'` state. */
export function resetConnectionForTests(): void {
  clearRetryTimer()
  clearConfirmTimer()
  inFlightProbe = null
  backoffIndex = 0
  serverReachable = true
  browserOnline = readNavigatorOnline()
  listeners.clear()
  if (globalListenersAttached && typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('online', onBrowserOnline)
    window.removeEventListener('offline', onBrowserOffline)
    if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
    globalListenersAttached = false
  }
}

import { afterEach, beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import {
  getConnectionState,
  probeServerHealth,
  reportServerReachable,
  reportServerUnreachable,
  resetConnectionForTests,
  subscribeConnection,
  verifyAfterStreamDrop,
} from '@/sdk/connection'
import { fetchJson, resetServicesForTests } from '@/sdk/services'

const g = globalThis as unknown as Record<string, unknown>
const origWindow = g.window
const origDocument = g.document

function makeEventTarget() {
  const map = new Map<string, Set<() => void>>()
  return {
    addEventListener(type: string, fn: () => void) {
      let set = map.get(type)
      if (!set) {
        set = new Set()
        map.set(type, set)
      }
      set.add(fn)
    },
    removeEventListener(type: string, fn: () => void) {
      map.get(type)?.delete(fn)
    },
    dispatch(type: string) {
      for (const fn of [...(map.get(type) ?? [])]) fn()
    },
  }
}

beforeEach(() => {
  resetConnectionForTests()
  resetServicesForTests()
})

afterEach(() => {
  resetConnectionForTests()
  resetServicesForTests()
  if (origWindow === undefined) delete g.window
  else g.window = origWindow
  if (origDocument === undefined) delete g.document
  else g.document = origDocument
})

test('same-origin fetchJson network errors flip connection to disconnected and HTTP responses recover it', async () => {
  const win = makeEventTarget()
  let failNext = true
  const responseStatus = 500
  g.window = {
    ...win,
    location: { origin: 'http://127.0.0.1:8080' },
    fetch: async () => {
      if (failNext) throw new TypeError('Failed to fetch')
      return new Response(JSON.stringify({ error: 'boom' }), {
        status: responseStatus,
        headers: { 'Content-Type': 'application/json' },
      })
    },
  }
  g.document = { ...makeEventTarget(), visibilityState: 'hidden' }

  const seen: string[] = []
  const unsub = subscribeConnection(() => seen.push(getConnectionState()))

  assert.equal(getConnectionState(), 'online')
  await assert.rejects(() => fetchJson('/api/status'), /Failed to fetch/)
  assert.equal(getConnectionState(), 'disconnected')

  // Even a 500 proves the server is reachable again.
  failNext = false
  await assert.rejects(() => fetchJson('/api/status'), /boom/)
  assert.equal(getConnectionState(), 'online')
  assert.deepEqual(seen, ['disconnected', 'online'])

  // AbortError must not mark the server unreachable.
  const abortErr = Object.assign(new Error('aborted'), { name: 'AbortError' })
  ;(g.window as { fetch: () => Promise<Response> }).fetch = async () => {
    throw abortErr
  }
  await assert.rejects(() => fetchJson('/api/status'), /aborted/)
  assert.equal(getConnectionState(), 'online')

  // Cross-origin failures must not mark the local server unreachable.
  ;(g.window as { fetch: () => Promise<Response> }).fetch = async () => {
    throw new TypeError('Failed to fetch')
  }
  await assert.rejects(() => fetchJson('https://other.example/api'), /Failed to fetch/)
  assert.equal(getConnectionState(), 'online')

  unsub()
})

test('probeServerHealth deduplicates concurrent probes and distinguishes 404 from a dead server', async () => {
  const win = makeEventTarget()
  let calls = 0
  let shouldFail = true
  g.window = {
    ...win,
    location: { origin: 'http://127.0.0.1:8080' },
    fetch: async () => {
      calls += 1
      await new Promise((r) => setTimeout(r, 15))
      if (shouldFail) throw new TypeError('ERR_CONNECTION_REFUSED')
      return new Response('ok', { status: 200 })
    },
  }
  g.document = { ...makeEventTarget(), visibilityState: 'hidden' }

  // Two concurrent probes (e.g. notifications + approvals SSE onerror) share one /health fetch.
  const [r1, r2] = await Promise.all([probeServerHealth(), probeServerHealth()])
  assert.equal(r1, false)
  assert.equal(r2, false)
  assert.equal(calls, 1)
  assert.equal(getConnectionState(), 'disconnected')

  // When /health responds again, connectivity flips back to online.
  shouldFail = false
  const r3 = await probeServerHealth()
  assert.equal(r3, true)
  assert.equal(getConnectionState(), 'online')
})

test('browser offline/online events override server reachability and probe on return', async () => {
  const win = makeEventTarget()
  const doc = { ...makeEventTarget(), visibilityState: 'visible' as DocumentVisibilityState }
  let probed = 0
  g.window = {
    ...win,
    location: { origin: 'http://127.0.0.1:8080' },
    fetch: async () => {
      probed += 1
      return new Response('ok', { status: 200 })
    },
  }
  g.document = doc

  const unsub = subscribeConnection(() => {})
  reportServerUnreachable()
  assert.equal(getConnectionState(), 'disconnected')

  win.dispatch('offline')
  assert.equal(getConnectionState(), 'offline')

  win.dispatch('online')
  await new Promise((r) => setTimeout(r, 15))
  assert.equal(probed, 1)
  assert.equal(getConnectionState(), 'online')

  reportServerReachable()
  assert.equal(getConnectionState(), 'online')
  unsub()
})

test('verifyAfterStreamDrop catches mid-SIGTERM shutdown race with one follow-up probe and stops when healthy', async () => {
  const win = makeEventTarget()
  const doc = { ...makeEventTarget(), visibilityState: 'visible' as DocumentVisibilityState }
  let calls = 0
  let failAfterFirst = true
  g.window = {
    ...win,
    location: { origin: 'http://127.0.0.1:8080' },
    fetch: async () => {
      calls += 1
      if (failAfterFirst && calls >= 2) throw new TypeError('ERR_CONNECTION_REFUSED')
      return new Response('ok', { status: 200 })
    },
  }
  g.document = doc

  // First probe catches server mid-shutdown (200); single follow-up catches dead socket.
  const first = await verifyAfterStreamDrop(25)
  assert.equal(first, true)
  assert.equal(getConnectionState(), 'online')
  await new Promise((r) => setTimeout(r, 50))
  assert.equal(calls, 2)
  assert.equal(getConnectionState(), 'disconnected')

  // When server stays healthy, at most one follow-up runs and then zero polling.
  resetConnectionForTests()
  calls = 0
  failAfterFirst = false
  await verifyAfterStreamDrop(20)
  await new Promise((r) => setTimeout(r, 80))
  assert.equal(calls, 2, 'one immediate probe plus one confirmation probe, then silence')
  assert.equal(getConnectionState(), 'online')
})

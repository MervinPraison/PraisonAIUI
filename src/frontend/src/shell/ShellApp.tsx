/**
 * Root component: theme provider, manifest bootstrap, plugin loading, toaster.
 */
import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { ThemeProvider, useTheme } from 'next-themes'
import { preloadLegacyRuntime } from '@/legacy/runtime'
import { fetchManifest, type ShellManifest } from '@/sdk/manifest'
import { useToasterRequested } from '@/sdk/notify'
import { getPage } from '@/sdk/registry'
import { activateShell, provideShellHost } from '@/sdk/services'
import { seedManifestContributions } from '@/sdk/contributions'
import { loadManifestPlugins } from '@/sdk/install'
import { BootError, BootSkeleton, TokenGate } from './BootScreen'
import { ShellContext, type ShellState } from './context'
import { shellDefaultTheme } from './defaultTheme'
import { needsLegacyRuntime } from './nav'
import { afterFirstPage, preloadCommandPalette } from './palette'
import ReactShell from './ReactShell'

const ShellToaster = lazy(() => import('./ShellToaster'))

type Boot =
  | { status: 'ready'; manifest: ShellManifest }
  | { status: 'loading' }
  | { status: 'auth' }
  | { status: 'error'; message: string }

/** Run `fn` when the browser is idle (or soon, where requestIdleCallback is missing). */
function onIdle(fn: () => void): () => void {
  if (typeof window.requestIdleCallback === 'function') {
    const id = window.requestIdleCallback(fn, { timeout: 3000 })
    return () => window.cancelIdleCallback(id)
  }
  const id = window.setTimeout(fn, 300)
  return () => window.clearTimeout(id)
}

function hasPluginModules(m: ShellManifest): boolean {
  return m.blocks.length > 0 || m.toolRenderers.length > 0 || m.pages.some((p) => p.kind === 'react' && !!p.module)
}

// One plugin load per manifest, even under StrictMode's double effects.
const pluginLoads = new WeakMap<ShellManifest, Promise<void>>()
function loadPluginsOnce(m: ShellManifest): Promise<void> {
  let p = pluginLoads.get(m)
  if (!p) {
    p = Promise.resolve()
      .then(() => loadManifestPlugins(m))
      .catch((err: unknown) => console.warn('[aiui shell] plugin loading failed', err))
    pluginLoads.set(m, p)
  }
  return p
}

function ShellReady({ manifest }: { manifest: ShellManifest }) {
  const [pluginsSettled, setPluginsSettled] = useState(() => !hasPluginModules(manifest))

  useEffect(() => {
    let alive = true
    void loadPluginsOnce(manifest).finally(() => {
      if (alive) setPluginsSettled(true)
    })
    const cancelIdle = onIdle(() => {
      // Only when a page will actually use it: an app whose pages are all
      // React, blocks or iframes never downloads dashboard.js.
      if (needsLegacyRuntime(manifest, (id) => getPage(id) !== undefined)) preloadLegacyRuntime()
    })
    // The palette is warmed only once the routed page is on screen, so its
    // chunks never compete with the page's (on /chat they used to load
    // alongside ChatPage and delay the composer).
    const cancelPalette = afterFirstPage(() => onIdle(preloadCommandPalette))
    return () => {
      alive = false
      cancelIdle()
      cancelPalette()
    }
  }, [manifest])

  const state = useMemo<ShellState>(() => ({ manifest, pluginsSettled }), [manifest, pluginsSettled])
  return (
    <ShellContext.Provider value={state}>
      <ReactShell />
    </ShellContext.Provider>
  )
}

function ThemeHostBridge() {
  const { setTheme } = useTheme()
  useEffect(() => {
    provideShellHost({ setThemeMode: (mode) => setTheme(mode) })
  }, [setTheme])
  return null
}

function ToasterHost() {
  const requested = useToasterRequested()
  if (!requested) return null
  return (
    <Suspense fallback={null}>
      <ShellToaster />
    </Suspense>
  )
}

/**
 * The manifest is known: publish it to the SDK (useManifest) and run the
 * onActivate hooks, which is how first-party plugins (src/builtin) register
 * the pages this manifest lists. It happens before anything renders, so a deep
 * link to one of those pages resolves on the first paint. Idempotent.
 */
function ready(manifest: ShellManifest): Boot {
  // Plugins' declared settings sections, nav groups and theme presets
  // (Python settings() / nav_groups() / themes()), before the first render.
  seedManifestContributions(manifest)
  activateShell(manifest)
  return { status: 'ready', manifest }
}

async function loadManifest(): Promise<Boot> {
  let status = 0
  const trackingFetch: typeof fetch = async (input, init) => {
    const res = await window.fetch(input, init)
    status = res.status
    return res
  }
  try {
    return ready(await fetchManifest(trackingFetch))
  } catch (err) {
    if (status === 401 || status === 403) return { status: 'auth' }
    const detail = err instanceof Error ? err.message : String(err)
    return { status: 'error', message: `The server did not return the app manifest (${detail}).` }
  }
}

export function ShellApp({ initialManifest }: { initialManifest: ShellManifest | null }) {
  const [boot, setBoot] = useState<Boot>(() =>
    initialManifest ? ready(initialManifest) : { status: 'loading' },
  )

  useEffect(() => {
    if (boot.status !== 'loading') return
    let cancelled = false
    void loadManifest().then((next) => {
      if (!cancelled) setBoot(next)
    })
    return () => {
      cancelled = true
    }
  }, [boot.status])

  useEffect(() => {
    if (boot.status !== 'ready') return
    let alive = true
    const onBadges = (e: Event) => {
      const detail = (e as CustomEvent<Record<string, unknown>>).detail
      if (!detail || typeof detail !== 'object') return
      setBoot((cur) => {
        if (cur.status !== 'ready') return cur
        let changed = false
        const pages = cur.manifest.pages.map((p) => {
          if (!(p.id in detail)) return p
          const v = detail[p.id]
          const nextBadge = v === null || v === undefined || v === false || v === '' ? undefined : String(v).trim() || undefined
          if (p.badge === nextBadge) return p
          changed = true
          const copy = { ...p }
          if (nextBadge) copy.badge = nextBadge
          else delete copy.badge
          return copy
        })
        if (!changed) return cur
        const manifest = { ...cur.manifest, pages }
        activateShell(manifest)
        return { status: 'ready', manifest }
      })
    }
    const onRefresh = () => {
      void fetchManifest()
        .then((next) => {
          if (!alive) return
          activateShell(next)
          setBoot({ status: 'ready', manifest: next })
        })
        .catch(() => undefined)
    }
    window.addEventListener('aiui:badges-update', onBadges)
    window.addEventListener('aiui:manifest-refresh', onRefresh)
    return () => {
      alive = false
      window.removeEventListener('aiui:badges-update', onBadges)
      window.removeEventListener('aiui:manifest-refresh', onRefresh)
    }
  }, [boot.status])

  const reload = () => setBoot({ status: 'loading' })

  return (
    <ThemeProvider attribute="class" storageKey="aiui-theme-preference" defaultTheme={shellDefaultTheme()} enableSystem disableTransitionOnChange>
      <ThemeHostBridge />
      {boot.status === 'ready' ? (
        <ShellReady manifest={boot.manifest} />
      ) : boot.status === 'auth' ? (
        <TokenGate onAuthenticated={reload} />
      ) : boot.status === 'error' ? (
        <BootError message={boot.message} onRetry={reload} />
      ) : (
        <BootSkeleton />
      )}
      <ToasterHost />
    </ThemeProvider>
  )
}

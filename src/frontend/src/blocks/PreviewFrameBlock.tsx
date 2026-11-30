/**
 * Origin-gated URL preview frame block (`preview_frame`).
 *
 * Distinct from the stricter inline `html` (`srcDoc`) block: loads a live site
 * from an explicitly approved second origin (e.g. a CMS staging build or local
 * dev server) under a restrictive sandbox while preserving parent navigation
 * isolation. The embedding host's CSP (`frame-src`) remains authoritative.
 */
import { useEffect, useState } from 'react'
import { ExternalLink, Monitor, Smartphone, Tablet } from 'lucide-react'
import type { BlockNode } from '@/sdk/registry'
import { arr, str } from './normalize'

type ViewportPreset = 'desktop' | 'tablet' | 'mobile'

const VIEWPORT_WIDTHS: Record<ViewportPreset, string> = {
  desktop: '100%',
  tablet: '768px',
  mobile: '390px',
}

const DEFAULT_SANDBOX = 'allow-scripts allow-same-origin allow-forms'
// Tokens that would let the framed page hijack the parent window's location.
const FORBIDDEN_SANDBOX = new Set([
  'allow-top-navigation',
  'allow-top-navigation-by-user-activation',
  'allow-top-navigation-to-custom-protocols',
  'allow-popups-to-escape-sandbox',
])

/** Normalize a list of explicit `http(s)://host[:port]` origins. Rejects `*` and non-http(s). */
// eslint-disable-next-line react-refresh/only-export-components -- shared pure validator
export function parseAllowedOrigins(raw: unknown): Set<string> {
  const out = new Set<string>()
  const list = typeof raw === 'string' ? [raw] : arr(raw)
  for (const item of list) {
    if (typeof item !== 'string') continue
    const trimmed = item.trim()
    if (!trimmed || trimmed === '*') continue
    try {
      const parsed = new URL(trimmed)
      if ((parsed.protocol === 'http:' || parsed.protocol === 'https:') && !parsed.username && !parsed.password) {
        out.add(parsed.origin)
      }
    } catch {
      // ignore malformed origin entries
    }
  }
  return out
}

/** Validate a preview URL against the explicit allowlist. Returns normalized href or an error reason. */
// eslint-disable-next-line react-refresh/only-export-components -- shared pure validator
export function validatePreviewUrl(
  rawUrl: string,
  allowedOrigins: Set<string>,
): { ok: true; href: string; origin: string } | { ok: false; reason: string } {
  const trimmed = rawUrl.trim()
  if (!trimmed) return { ok: false, reason: 'Preview URL is empty.' }
  if (allowedOrigins.size === 0) {
    return { ok: false, reason: 'Preview blocked: no allowed_origins were configured.' }
  }
  let parsed: URL
  try {
    parsed = new URL(trimmed)
  } catch {
    return { ok: false, reason: 'Preview URL is not a valid absolute HTTP(S) URL.' }
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return { ok: false, reason: `Preview URL scheme "${parsed.protocol}" is not permitted.` }
  }
  if (parsed.username || parsed.password) {
    return { ok: false, reason: 'Preview URL must not embed credentials.' }
  }
  if (!allowedOrigins.has(parsed.origin)) {
    return { ok: false, reason: `Origin "${parsed.origin}" is not in allowed_origins.` }
  }
  return { ok: true, href: parsed.href, origin: parsed.origin }
}

/**
 * Filter sandbox tokens so parent navigation isolation is always preserved.
 * When the framed origin is the host's own origin, `allow-same-origin` is
 * dropped: with `allow-scripts` it would let the page remove its own sandbox
 * and reach the host's DOM and stored token (R9).
 */
// eslint-disable-next-line react-refresh/only-export-components -- shared pure validator
export function sanitizeSandbox(raw: string, sameOriginAsHost = false): string {
  let tokens = (raw.trim() || DEFAULT_SANDBOX)
    .split(/\s+/)
    .map((t) => t.trim().toLowerCase())
    .filter((t) => t && !FORBIDDEN_SANDBOX.has(t))
  if (tokens.length === 0) tokens = DEFAULT_SANDBOX.split(' ')
  if (sameOriginAsHost) tokens = tokens.filter((t) => t !== 'allow-same-origin')
  return tokens.join(' ')
}

function normalizeHeight(raw: unknown): string {
  if (typeof raw === 'number' && Number.isFinite(raw) && raw >= 120 && raw <= 4000) return `${raw}px`
  const s = str(raw).trim()
  if (/^\d+(px|vh|rem|%)$/.test(s)) return s
  return '640px'
}

export function PreviewFrameBlock({ node }: { node: BlockNode }) {
  const p = node.props ?? {}
  const title = str(p.title, 'Site preview')
  const height = normalizeHeight(p.height)
  const initialVp = str(p.viewport, 'desktop') as ViewportPreset
  const [viewport, setViewport] = useState<ViewportPreset>(
    initialVp in VIEWPORT_WIDTHS ? initialVp : 'desktop',
  )
  const [loading, setLoading] = useState(true)

  const allowed = parseAllowedOrigins(p.allowed_origins ?? p.allowedOrigins)
  const check = validatePreviewUrl(str(p.url ?? p.src), allowed)
  const sandbox = sanitizeSandbox(
    str(p.sandbox),
    check.ok && typeof window !== 'undefined' && check.origin === window.location.origin,
  )
  const showOpenLink = p.open_in_new_tab !== false && p.openInNewTab !== false
  const showViewportControls = p.viewport_controls !== false && p.viewportControls !== false

  const targetHref = check.ok ? check.href : ''
  useEffect(() => {
    setLoading(Boolean(targetHref))
  }, [targetHref])

  if (!check.ok) {
    return (
      <div
        role="alert"
        data-aiui-preview-blocked="true"
        className="flex min-w-0 flex-col gap-1 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-sm text-foreground"
      >
        <span className="font-medium">{title}</span>
        <span className="text-xs text-muted-foreground">{check.reason}</span>
      </div>
    )
  }

  return (
    <div
      data-aiui-preview-frame="true"
      className="flex min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2 text-xs">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate font-medium text-foreground">{title}</span>
          {loading && (
            <span className="text-muted-foreground" aria-live="polite" data-aiui-preview-loading="true">
              Loading preview…
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {showViewportControls && (
            <div className="flex items-center rounded-md border border-border p-0.5" role="group" aria-label="Preview viewport">
              {(
                [
                  ['desktop', 'Desktop viewport', Monitor],
                  ['tablet', 'Tablet viewport', Tablet],
                  ['mobile', 'Mobile viewport', Smartphone],
                ] as const
              ).map(([key, label, Icon]) => (
                <button
                  key={key}
                  type="button"
                  aria-label={label}
                  aria-pressed={viewport === key}
                  onClick={() => setViewport(key)}
                  className={`rounded px-1.5 py-1 transition-colors ${
                    viewport === key
                      ? 'bg-accent text-accent-foreground'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <Icon aria-hidden className="size-3.5" />
                </button>
              ))}
            </div>
          )}
          {showOpenLink && (
            <a
              href={check.href}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs font-medium text-foreground hover:bg-accent"
            >
              Open in new tab
              <ExternalLink aria-hidden className="size-3" />
            </a>
          )}
        </div>
      </div>
      <div className="flex min-w-0 justify-center overflow-x-auto bg-muted/30">
        <iframe
          title={title}
          src={check.href}
          sandbox={sandbox}
          referrerPolicy="no-referrer"
          loading="lazy"
          onLoad={() => setLoading(false)}
          className="block max-w-full border-0 bg-background transition-[width] duration-150"
          style={{ width: VIEWPORT_WIDTHS[viewport], height }}
        />
      </div>
    </div>
  )
}

export default PreviewFrameBlock

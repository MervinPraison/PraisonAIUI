/**
 * The live A2UI preview beside the React chat on the `chat-canvas` page
 * (lazy chunk; ChatPage loads it on that page only). Python
 * `aiui.set_chat_preview(enabled, surface_id, width)` writes `chat.preview`
 * into /ui-config.json; this panel reads it, and renders nothing when it is
 * off. The surface comes from GET /api/surfaces/{id}: on mount, when a run
 * ends (`refreshKey`), from the refresh button, and every few seconds while
 * the tab is visible (so `push_surface()` from an action handler shows up).
 * Desktop only, as the dashboard's chat-canvas view; collapsible.
 */
import { useCallback, useEffect, useState, type JSX } from 'react'
import { PanelRightClose, PanelRightOpen, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { SurfaceHost } from '@/surfaces/SurfaceHost'

export interface ChatPreviewConfig {
  enabled: boolean
  surfaceId: string
  width: string
}

const POLL_MS = 4000

/** `chat.preview` of a ui-config.json body, with the server's defaults; off unless `enabled` is true. */
export function readPreviewConfig(cfg: unknown): ChatPreviewConfig {
  const chat = cfg && typeof cfg === 'object' ? (cfg as { chat?: unknown }).chat : undefined
  const raw = chat && typeof chat === 'object' ? (chat as { preview?: unknown }).preview : undefined
  const p = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const str = (v: unknown, d: string) => (typeof v === 'string' && v.trim() ? v.trim() : d)
  return { enabled: p.enabled === true, surfaceId: str(p.surfaceId, 'main'), width: str(p.width, '40%') }
}

export default function SurfacePreview({ refreshKey, sessionId }: { refreshKey?: unknown; sessionId?: string | null }): JSX.Element | null {
  const [cfg, setCfg] = useState<ChatPreviewConfig | null>(null)
  const [messages, setMessages] = useState<Record<string, unknown>[]>([])
  const [collapsed, setCollapsed] = useState(false)
  const surfaceId = cfg?.surfaceId

  useEffect(() => {
    let alive = true
    fetch('/ui-config.json')
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => alive && setCfg(readPreviewConfig(body)))
      .catch(() => alive && setCfg(readPreviewConfig(null)))
    return () => {
      alive = false
    }
  }, [])

  const load = useCallback(async () => {
    if (!surfaceId) return
    try {
      const res = await fetch(`/api/surfaces/${encodeURIComponent(surfaceId)}`)
      if (res.status === 404) return setMessages([])
      if (!res.ok) return
      const data = (await res.json()) as { messages?: unknown }
      const next = Array.isArray(data.messages) ? (data.messages as Record<string, unknown>[]) : []
      setMessages((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next))
    } catch {
      /* offline: keep what is on screen */
    }
  }, [surfaceId])

  const enabled = cfg?.enabled === true
  useEffect(() => {
    if (enabled) void load()
  }, [enabled, load, refreshKey])

  useEffect(() => {
    if (!enabled || collapsed) return
    const id = window.setInterval(() => {
      if (document.visibilityState === 'visible') void load()
    }, POLL_MS)
    return () => window.clearInterval(id)
  }, [enabled, collapsed, load])

  if (!cfg?.enabled) return null
  const title = `A2UI · ${cfg.surfaceId}`
  return (
    <aside
      className={cn('hidden min-h-0 shrink-0 flex-col border-l border-border/70 bg-card lg:flex', !collapsed && 'max-w-[55%] min-w-[280px]')}
      style={collapsed ? undefined : { width: cfg.width }}
      aria-label="A2UI live preview"
      data-testid="a2ui-preview"
      data-surface-id={cfg.surfaceId}
    >
      <div className="flex h-12 shrink-0 items-center gap-1 border-b border-border/70 px-2">
        <Button
          variant="ghost"
          size="icon-sm"
          className="text-muted-foreground hover:text-foreground"
          onClick={() => setCollapsed((c) => !c)}
          aria-label={collapsed ? 'Show preview' : 'Hide preview'}
          aria-expanded={!collapsed}
        >
          {collapsed ? <PanelRightOpen /> : <PanelRightClose />}
        </Button>
        {!collapsed && (
          <>
            <span className="min-w-0 flex-1 truncate text-sm font-medium text-muted-foreground">{title}</span>
            <Button variant="ghost" size="icon-sm" className="text-muted-foreground hover:text-foreground" onClick={() => void load()} aria-label="Refresh preview">
              <RefreshCw />
            </Button>
          </>
        )}
      </div>
      {!collapsed && (
        <div className="min-h-0 flex-1 overflow-auto p-3">
          {messages.length ? (
            <SurfaceHost mode="auto" messages={messages} surfaceId={cfg.surfaceId} sessionId={sessionId ?? undefined} />
          ) : (
            <p className="text-sm text-muted-foreground">Nothing on this surface yet.</p>
          )}
        </div>
      )}
    </aside>
  )
}

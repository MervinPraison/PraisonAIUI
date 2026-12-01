/**
 * The `chat-canvas` page in the app shell: the React chat, plus a live A2UI
 * surface beside it when the app called `aiui.set_chat_preview(True)`
 * (`chat.preview` in /ui-config.json). Without that setting the page is the
 * plain chat, as before. The vanilla dashboard does the same in
 * plugins/views/chat-canvas.js.
 *
 * The aside loads `GET /api/surfaces/{id}` and follows `a2ui_surface` events
 * on the chat WebSocket (what `aiui.push_surface()` broadcasts). It is hidden
 * below the `md` breakpoint; /canvas shows the same surface full page.
 */
import { useCallback, useEffect, useState, type JSX } from 'react'
import { RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { ShellPage } from '@/sdk/manifest'
import { openWebSocket } from '@/sdk/realtime'
import { fetchJson } from '@/sdk/services'
import { SurfaceHost } from '@/surfaces/SurfaceHost'
import ChatPage from './ChatPage'
import { readChatPreview, type ChatPreviewConfig } from './chatPreview'

type Messages = Record<string, unknown>[]

export function PreviewAside({
  surfaceId,
  width,
  messages,
  onRefresh,
}: ChatPreviewConfig & { messages: Messages; onRefresh?: () => void }): JSX.Element {
  return (
    <aside
      aria-label="A2UI live preview"
      data-testid="a2ui-preview"
      data-surface-id={surfaceId}
      className="hidden min-h-0 shrink-0 flex-col border-l border-border bg-background md:flex"
      style={{ width }}
    >
      <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
        <span className="truncate text-sm font-medium text-foreground">A2UI · {surfaceId}</span>
        <Button type="button" variant="ghost" size="icon" aria-label="Refresh preview" title="Refresh preview" onClick={onRefresh}>
          <RefreshCw aria-hidden />
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-3">
        {messages.length ? (
          <SurfaceHost mode="auto" messages={messages} surfaceId={surfaceId} />
        ) : (
          <p className="text-sm text-muted-foreground">No surface yet. The agent or app fills it with push_surface().</p>
        )}
      </div>
    </aside>
  )
}

function LivePreview({ surfaceId, width }: ChatPreviewConfig): JSX.Element {
  const [messages, setMessages] = useState<Messages>([])

  const load = useCallback(() => {
    fetchJson<{ messages?: Messages }>(`/api/surfaces/${encodeURIComponent(surfaceId)}`)
      .then((d) => setMessages(Array.isArray(d?.messages) ? d.messages : []))
      .catch(() => setMessages([])) // 404: no surface yet
  }, [surfaceId])

  useEffect(load, [load])

  useEffect(() => {
    let ws: WebSocket | null = null
    let closed = false
    openWebSocket('/api/chat/ws')
      .then((sock) => {
        if (closed) return sock.close()
        ws = sock
        sock.onmessage = (ev) => {
          try {
            const data = JSON.parse(String(ev.data)) as { type?: string; surface_id?: string; messages?: unknown }
            if (data.type === 'a2ui_surface' && data.surface_id === surfaceId && Array.isArray(data.messages)) {
              setMessages(data.messages as Messages)
            }
          } catch {
            /* not JSON */
          }
        }
      })
      .catch(() => {
        /* the refresh button still works */
      })
    return () => {
      closed = true
      ws?.close()
    }
  }, [surfaceId])

  return <PreviewAside surfaceId={surfaceId} width={width} messages={messages} onRefresh={load} />
}

export default function ChatPreviewPage({ page }: { page: ShellPage }): JSX.Element {
  const [preview, setPreview] = useState<ChatPreviewConfig | null>(null)

  useEffect(() => {
    let live = true
    fetchJson('/ui-config.json')
      .then((cfg) => live && setPreview(readChatPreview(cfg)))
      .catch(() => {
        /* no preview: plain chat */
      })
    return () => {
      live = false
    }
  }, [])

  if (!preview) return <ChatPage page={page} />
  return (
    <div className="flex h-full min-h-0 w-full min-w-0">
      <div className="min-h-0 min-w-0 flex-1">
        <ChatPage page={page} />
      </div>
      <LivePreview {...preview} />
    </div>
  )
}

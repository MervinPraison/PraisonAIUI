/** Config parsing and surface fetch helpers for the chat-canvas A2UI preview. */

export interface ChatPreviewConfig {
  enabled: boolean
  surfaceId: string
  width: string
}

/** `chat.preview` of a ui-config.json body, with the server's defaults; off unless `enabled` is true. */
export function readPreviewConfig(cfg: unknown): ChatPreviewConfig {
  const chat = cfg && typeof cfg === 'object' ? (cfg as { chat?: unknown }).chat : undefined
  const raw = chat && typeof chat === 'object' ? (chat as { preview?: unknown }).preview : undefined
  const p = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const str = (v: unknown, d: string) => (typeof v === 'string' && v.trim() ? v.trim() : d)
  return { enabled: p.enabled === true, surfaceId: str(p.surfaceId, 'main'), width: str(p.width, '40%') }
}

/** Fetch current A2UI messages for `surfaceId`. Returns `null` on offline / non-404 error. */
export async function fetchSurfaceMessages(
  surfaceId: string,
  signal?: AbortSignal,
): Promise<Record<string, unknown>[] | null> {
  try {
    const res = await fetch(`/api/surfaces/${encodeURIComponent(surfaceId)}`, { signal })
    if (res.status === 404) return []
    if (!res.ok) return null
    const data = (await res.json()) as { messages?: unknown }
    return Array.isArray(data.messages) ? (data.messages as Record<string, unknown>[]) : []
  } catch {
    return null
  }
}

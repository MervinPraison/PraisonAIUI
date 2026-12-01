/** `chat.preview` from /ui-config.json (`aiui.set_chat_preview()`), read by ./ChatPreviewPage. */
export interface ChatPreviewConfig {
  surfaceId: string
  width: string
}

const DEFAULT_WIDTH = '40%'
const CSS_LENGTH = /^\d+(\.\d+)?(%|px|rem|em|vw)$/

/** `chat.preview` from ui-config.json, or null when the preview is off. */
export function readChatPreview(cfg: unknown): ChatPreviewConfig | null {
  const chat = (cfg as { chat?: { preview?: Record<string, unknown> } } | null)?.chat
  const p = chat?.preview
  if (!p || p.enabled !== true) return null
  const surfaceId = typeof p.surfaceId === 'string' && p.surfaceId ? p.surfaceId : 'main'
  const width = typeof p.width === 'string' && CSS_LENGTH.test(p.width.trim()) ? p.width.trim() : DEFAULT_WIDTH
  return { surfaceId, width }
}

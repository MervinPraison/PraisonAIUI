// npm test -- chat-engine/ChatPreviewPage
// The chat-canvas page's A2UI preview aside reads `chat.preview` from ui-config.json (#713).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { PreviewAside } from './ChatPreviewPage'
import { readChatPreview } from './chatPreview'

test('readChatPreview: on only when chat.preview.enabled is true', () => {
  assert.equal(readChatPreview(null), null)
  assert.equal(readChatPreview({}), null)
  assert.equal(readChatPreview({ chat: { preview: { enabled: false, surfaceId: 'main', width: '40%' } } }), null)
  assert.deepEqual(readChatPreview({ chat: { preview: { enabled: true, surfaceId: 'main', width: '38%' } } }), {
    surfaceId: 'main',
    width: '38%',
  })
})

test('readChatPreview: defaults the surface id and rejects a width that is not a plain CSS length', () => {
  assert.deepEqual(readChatPreview({ chat: { preview: { enabled: true } } }), { surfaceId: 'main', width: '40%' })
  assert.deepEqual(readChatPreview({ chat: { preview: { enabled: true, surfaceId: 'demo', width: '420px' } } }), {
    surfaceId: 'demo',
    width: '420px',
  })
  assert.equal(readChatPreview({ chat: { preview: { enabled: true, width: 'calc(100% - 1px); color:red' } } })?.width, '40%')
})

test('PreviewAside: labelled region with the surface id, width and an empty state', () => {
  const html = renderToStaticMarkup(<PreviewAside surfaceId="main" width="38%" messages={[]} />)
  assert.match(html, /<aside[^>]*aria-label="A2UI live preview"/)
  assert.match(html, /data-testid="a2ui-preview"/)
  assert.match(html, /data-surface-id="main"/)
  assert.match(html, /width:38%/)
  assert.match(html, /A2UI · main/)
  assert.match(html, /aria-label="Refresh preview"/)
  assert.match(html, /No surface yet/)
})

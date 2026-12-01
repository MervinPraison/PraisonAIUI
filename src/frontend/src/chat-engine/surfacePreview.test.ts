// npm test -- chat-engine/surfacePreview
// `chat.preview` from /ui-config.json (aiui.set_chat_preview) drives the
// chat-canvas page's A2UI aside: off unless enabled, server defaults otherwise.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readPreviewConfig } from './surfacePreviewConfig'

test('enabled preview keeps surface id and width', () => {
  assert.deepEqual(readPreviewConfig({ chat: { preview: { enabled: true, surfaceId: 'demo', width: '38%' } } }), {
    enabled: true,
    surfaceId: 'demo',
    width: '38%',
  })
})

test('missing or disabled preview is off, with defaults', () => {
  const off = { enabled: false, surfaceId: 'main', width: '40%' }
  assert.deepEqual(readPreviewConfig(null), off)
  assert.deepEqual(readPreviewConfig({ chat: {} }), off)
  assert.deepEqual(readPreviewConfig({ chat: { preview: { enabled: false, surfaceId: 'main', width: '40%' } } }), off)
  assert.deepEqual(readPreviewConfig({ chat: { preview: { enabled: 'yes', surfaceId: '', width: 3 } } }), off)
})

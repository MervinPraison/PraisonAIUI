import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  PreviewFrameBlock,
  parseAllowedOrigins,
  sanitizeSandbox,
  validatePreviewUrl,
} from '@/blocks/PreviewFrameBlock'

test('parseAllowedOrigins keeps explicit http(s) origins and rejects wildcards and unsafe schemes', () => {
  const origins = parseAllowedOrigins([
    'http://127.0.0.1:4173/docs',
    'https://preview.example.com:8443',
    '*',
    'javascript:alert(1)',
    'data:text/html,hi',
    'http://user:pass@127.0.0.1:4173',
    'not-a-url',
  ])
  assert.deepEqual([...origins].sort(), [
    'http://127.0.0.1:4173',
    'https://preview.example.com:8443',
  ])
})

test('validatePreviewUrl allows only URLs matching an explicit approved origin', () => {
  const allowed = parseAllowedOrigins(['http://127.0.0.1:4173'])

  const ok = validatePreviewUrl('http://127.0.0.1:4173/docs/intro?v=1', allowed)
  assert.equal(ok.ok, true)
  if (ok.ok) assert.equal(ok.href, 'http://127.0.0.1:4173/docs/intro?v=1')

  for (const bad of [
    '',
    '/relative/path',
    'http://127.0.0.1:9999/docs',
    'https://evil.example/docs',
    'javascript:alert(1)',
    'data:text/html,<script>1</script>',
    'http://user:pass@127.0.0.1:4173/docs',
  ]) {
    const res = validatePreviewUrl(bad, allowed)
    assert.equal(res.ok, false, `expected ${JSON.stringify(bad)} to be rejected`)
  }

  assert.equal(validatePreviewUrl('http://127.0.0.1:4173/', new Set()).ok, false)
})

test('sanitizeSandbox strips parent-navigation escape tokens', () => {
  assert.equal(
    sanitizeSandbox('allow-scripts allow-top-navigation allow-popups-to-escape-sandbox allow-forms'),
    'allow-scripts allow-forms',
  )
  assert.equal(sanitizeSandbox(''), 'allow-scripts allow-same-origin allow-forms')
  assert.equal(sanitizeSandbox('allow-top-navigation'), 'allow-scripts allow-same-origin allow-forms')
})

test('sanitizeSandbox never pairs allow-scripts with allow-same-origin for a host-origin preview (R9)', () => {
  assert.equal(sanitizeSandbox('', true), 'allow-scripts allow-forms')
  assert.equal(sanitizeSandbox('allow-scripts allow-same-origin', true), 'allow-scripts')
})

test('PreviewFrameBlock renders an alert without iframe when origin is unapproved and renders sandboxed iframe when approved', () => {
  const blocked = renderToStaticMarkup(
    <PreviewFrameBlock
      node={{
        type: 'preview_frame',
        props: {
          title: 'Staging preview',
          url: 'https://evil.example/docs',
          allowed_origins: ['http://127.0.0.1:4173'],
        },
      }}
    />,
  )
  assert.match(blocked, /data-aiui-preview-blocked="true"/)
  assert.match(blocked, /role="alert"/)
  assert.doesNotMatch(blocked, /<iframe/)

  const allowed = renderToStaticMarkup(
    <PreviewFrameBlock
      node={{
        type: 'preview_frame',
        props: {
          title: 'Staging preview',
          url: 'http://127.0.0.1:4173/docs/intro',
          allowed_origins: ['http://127.0.0.1:4173'],
          height: '520px',
          viewport: 'tablet',
        },
      }}
    />,
  )
  assert.match(allowed, /data-aiui-preview-frame="true"/)
  assert.match(allowed, /<iframe[^>]*src="http:\/\/127\.0\.0\.1:4173\/docs\/intro"/)
  assert.match(allowed, /sandbox="allow-scripts allow-same-origin allow-forms"/)
  assert.match(allowed, /referrerPolicy="no-referrer"|referrerpolicy="no-referrer"/)
  assert.match(allowed, /width:768px/)
  assert.match(allowed, /Open in new tab/)
  assert.match(allowed, /rel="noopener noreferrer"/)
})

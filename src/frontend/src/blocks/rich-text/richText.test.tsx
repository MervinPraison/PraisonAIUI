import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Fragment, Slice } from 'prosemirror-model'
import { renderToStaticMarkup } from 'react-dom/server'
import { RichTextInputBlock } from './RichTextInputBlock'
import {
  buildRichSchema,
  EMPTY_RICH_DOC,
  isSafeRichUrl,
  normalizeRichDoc,
  parsePreservedTypes,
  preservedSignature,
  sanitizePastedSlice,
} from './schema'

test('isSafeRichUrl permits safe links and rejects dangerous protocols', () => {
  for (const good of [
    'https://example.com/docs',
    'http://127.0.0.1:8080/page',
    'mailto:team@example.com',
    'tel:+15551234567',
    '/docs/getting-started',
    './sibling.md',
    '../parent/page',
    '#section-2',
    'guide/intro.md',
  ]) {
    assert.equal(isSafeRichUrl(good), true, `expected safe: ${good}`)
  }

  for (const bad of [
    '',
    '   ',
    'javascript:alert(1)',
    'JAVASCRIPT:alert(1)',
    'vbscript:msgbox(1)',
    'data:text/html,<script>alert(1)</script>',
    '//evil.example/phish',
    'https://example.com/with space',
    'https://example.com/\nnewline',
  ]) {
    assert.equal(isSafeRichUrl(bad), false, `expected rejected: ${JSON.stringify(bad)}`)
  }
})

test('parsePreservedTypes always includes preserved and validates custom host block types', () => {
  const defaults = parsePreservedTypes(undefined)
  assert.deepEqual(
    defaults.map((d) => d.type),
    ['preserved'],
  )

  const custom = parsePreservedTypes([
    { type: 'preserved', label: 'Special content', hint: 'View in themed preview' },
    { type: 'diagram_block', label: 'Diagram', hint: 'Rendered in preview' },
    'embed_block',
    { type: 'paragraph', label: 'Cannot override reserved' },
    { type: 'Bad-Name!', label: 'Invalid identifier' },
  ])

  assert.deepEqual(
    custom.map((d) => d.type),
    ['preserved', 'diagram_block', 'embed_block'],
  )
  assert.equal(custom[0].hint, 'View in themed preview')
  assert.equal(custom[1].label, 'Diagram')
})

test('buildRichSchema normalizes structured docs and tracks protected node order', () => {
  const types = parsePreservedTypes([{ type: 'diagram_block', label: 'Diagram', hint: 'Preview only' }])
  const schema = buildRichSchema(types)

  const doc = {
    type: 'doc',
    content: [
      { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: 'Overview' }] },
      {
        type: 'preserved',
        attrs: { id: 'p-1', label: 'Table', hint: 'View in themed preview' },
      },
      {
        type: 'code_block',
        attrs: { language: 'python' },
        content: [{ type: 'text', text: 'print("hi")' }],
      },
      {
        type: 'diagram_block',
        attrs: { id: 'd-1', label: 'Architecture', hint: 'Preview only' },
      },
    ],
  }

  const normalized = normalizeRichDoc(schema, doc)
  assert.equal(normalized.type, 'doc')
  assert.equal(normalized.content?.length, 4)

  const names = new Set(types.map((t) => t.type))
  const sigA = preservedSignature(schema.nodeFromJSON(normalized), names)
  assert.equal(sigA, 'preserved:p-1\u001fdiagram_block:d-1')

  // Swapping protected blocks changes signature (so filterTransaction rejects reorder).
  const swapped = {
    type: 'doc',
    content: [normalized.content![3], normalized.content![1]],
  }
  const sigB = preservedSignature(schema.nodeFromJSON(swapped), names)
  assert.notEqual(sigA, sigB)

  // Malformed value safely falls back to EMPTY_RICH_DOC.
  assert.deepEqual(normalizeRichDoc(schema, { type: 'invalid' }), EMPTY_RICH_DOC)
})

test('sanitizePastedSlice strips unsafe link marks and unsafe images while keeping safe content', () => {
  const schema = buildRichSchema(parsePreservedTypes(undefined))
  const unsafeLink = schema.marks.link.create({ href: 'javascript:alert(1)' })
  const safeLink = schema.marks.link.create({ href: 'https://ui.praison.ai' })
  const badImg = schema.nodes.image.create({ src: 'javascript:alert(1)', alt: 'bad' })
  const goodImg = schema.nodes.image.create({ src: 'https://ui.praison.ai/logo.png', alt: 'ok' })

  const para = schema.nodes.paragraph.create(null, [
    schema.text('click ', [unsafeLink]),
    schema.text('docs', [safeLink]),
    badImg,
    goodImg,
  ])
  const cleaned = sanitizePastedSlice(new Slice(Fragment.from(para), 0, 0), schema)
  const json = cleaned.content.firstChild!.toJSON() as {
    content: Array<{ type: string; text?: string; marks?: Array<{ type: string; attrs?: { href: string } }>; attrs?: { src: string } }>
  }

  assert.equal(json.content.length, 3)
  assert.equal(json.content[0].text, 'click ')
  assert.equal(json.content[0].marks, undefined)
  assert.equal(json.content[1].marks?.[0].attrs?.href, 'https://ui.praison.ai')
  assert.equal(json.content[2].type, 'image')
  assert.equal(json.content[2].attrs?.src, 'https://ui.praison.ai/logo.png')
})

test('RichTextInputBlock renders accessible toolbar, label, and JSON hidden input for forms', () => {
  const doc = {
    type: 'doc',
    content: [{ type: 'paragraph', content: [{ type: 'text', text: 'Hello world' }] }],
  }
  const html = renderToStaticMarkup(
    <RichTextInputBlock
      node={{
        type: 'rich_text_input',
        props: {
          name: 'body',
          label: 'Page content',
          value: doc,
          toolbar: ['style', 'bold', 'italic', 'undo', 'redo'],
        },
      }}
    />,
  )

  assert.match(html, /data-aiui-rich-text="true"/)
  assert.match(html, /Page content/)
  assert.match(html, /role="toolbar"/)
  assert.match(html, /aria-label="Bold"/)
  assert.match(html, /aria-label="Undo"/)
  assert.match(html, /name="body"/)
  assert.match(html, /data-aiui-json=""/)
  assert.match(html, /Hello world/)
  // Toolbar subset hides omitted Link/Image buttons.
  assert.doesNotMatch(html, /aria-label="Image"/)
  // The toolbar style select must not become a form field (fieldKey falls back to aria-label).
  assert.match(html, /<select[^>]*aria-labelledby=/)
  assert.doesNotMatch(html, /<select[^>]*(name|aria-label)=/)
})

test('host-supplied JSON with unsafe link/image URLs renders without href/src (R9)', () => {
  const schema = buildRichSchema(parsePreservedTypes(undefined))
  const linkToDOM = schema.marks.link.spec.toDOM!
  const imageToDOM = schema.nodes.image.spec.toDOM!
  const bad = schema.marks.link.create({ href: 'javascript:alert(1)' })
  const good = schema.marks.link.create({ href: 'https://ui.praison.ai' })
  assert.equal((linkToDOM(bad, true) as unknown as [string, Record<string, unknown>])[1].href, null)
  assert.equal((linkToDOM(good, true) as unknown as [string, Record<string, unknown>])[1].href, 'https://ui.praison.ai')
  const img = schema.nodes.image.create({ src: 'data:image/svg+xml,<svg onload=alert(1)>' })
  assert.equal((imageToDOM(img) as unknown as [string, Record<string, unknown>])[1].src, null)
})

/**
 * Structured ProseMirror schema, URL validation, and protected-block helpers
 * for `rich_text_input`. Pure module (no DOM required) so unit tests can
 * validate schema normalization, URL safety, and preserved-node invariants.
 */
import { Fragment, Node as PMNode, Schema, Slice, type MarkSpec, type NodeSpec } from 'prosemirror-model'
import { schema as basicSchema } from 'prosemirror-schema-basic'
import { addListNodes } from 'prosemirror-schema-list'
import { arr, isRecord, str } from '../normalize'

export interface RichDocJSON {
  type: 'doc'
  content?: Record<string, unknown>[]
}

export interface PreservedTypeSpec {
  type: string
  label: string
  hint: string
}

export const EMPTY_RICH_DOC: RichDocJSON = Object.freeze({
  type: 'doc',
  content: [{ type: 'paragraph' }],
})

const NODE_TYPE_RE = /^[a-z][a-z0-9_]{0,47}$/
const RESERVED_NODE_TYPES = new Set([
  'doc',
  'paragraph',
  'blockquote',
  'horizontal_rule',
  'heading',
  'code_block',
  'text',
  'image',
  'hard_break',
  'ordered_list',
  'bullet_list',
  'list_item',
])
const SAFE_PROTOCOLS = new Set(['http:', 'https:', 'mailto:', 'tel:'])

function hasControlOrSpace(value: string): boolean {
  for (let i = 0; i < value.length; i++) {
    const code = value.charCodeAt(i)
    if (code <= 0x20 || code === 0x7f) return true
  }
  return false
}

/**
 * Validate a link or image address for the rich-text editor.
 * Allows http(s), mailto, tel, and relative paths (/..., ./..., ../..., #...);
 * blocks javascript:, vbscript:, data:, and whitespace/control characters.
 */
export function isSafeRichUrl(raw: string): boolean {
  const value = raw.trim()
  if (!value || hasControlOrSpace(value)) return false
  if (value.startsWith('//')) return false
  if (value.startsWith('/') || value.startsWith('./') || value.startsWith('../') || value.startsWith('#')) {
    return true
  }
  try {
    const parsed = new URL(value)
    return SAFE_PROTOCOLS.has(parsed.protocol)
  } catch {
    // Reject scheme-like prefixes (e.g. javascript:...) that URL() rejected,
    // while allowing plain relative filenames like "guide/intro.md".
    return !/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(value)
  }
}

/** Parse host-defined `preserved_types`, always ensuring default `preserved` exists. */
export function parsePreservedTypes(raw: unknown): PreservedTypeSpec[] {
  const specs = new Map<string, PreservedTypeSpec>()
  specs.set('preserved', {
    type: 'preserved',
    label: 'Protected block',
    hint: '',
  })
  for (const entry of arr(raw)) {
    if (typeof entry === 'string') {
      const type = entry.trim()
      if (!NODE_TYPE_RE.test(type) || RESERVED_NODE_TYPES.has(type)) continue
      specs.set(type, { type, label: type.replace(/_/g, ' '), hint: '' })
      continue
    }
    if (!isRecord(entry)) continue
    const type = str(entry.type).trim()
    if (!NODE_TYPE_RE.test(type) || RESERVED_NODE_TYPES.has(type)) continue
    specs.set(type, {
      type,
      label: str(entry.label, type === 'preserved' ? 'Protected block' : type.replace(/_/g, ' ')),
      hint: str(entry.hint ?? entry.description),
    })
  }
  return [...specs.values()]
}

function preservedNodeSpec(spec: PreservedTypeSpec): NodeSpec {
  return {
    attrs: {
      id: { default: '' },
      label: { default: spec.label },
      hint: { default: spec.hint },
      data: { default: null },
    },
    group: 'block',
    atom: true,
    selectable: false,
    draggable: false,
    toDOM(node) {
      const label = str(node.attrs.label, spec.label)
      const hint = str(node.attrs.hint, spec.hint)
      const children: unknown[] = [['strong', { class: 'aiui-rich-preserved-label' }, label]]
      if (hint) children.push(['span', { class: 'aiui-rich-preserved-hint' }, hint])
      return [
        'div',
        {
          class: 'aiui-rich-preserved',
          contenteditable: 'false',
          'data-preserved-type': spec.type,
          'data-preserved-id': str(node.attrs.id),
        },
        ...children,
      ] as unknown as [string, ...unknown[]]
    },
  }
}

/** Build the ProseMirror schema with list support, code languages, safe URLs, and protected blocks. */
export function buildRichSchema(preservedTypes: readonly PreservedTypeSpec[]): Schema {
  let nodes = addListNodes(basicSchema.spec.nodes, 'paragraph block*', 'block')
    .update('code_block', {
      ...basicSchema.spec.nodes.get('code_block'),
      attrs: { language: { default: '' } },
      toDOM: (node) => ['pre', { 'data-language': str(node.attrs.language) }, ['code', 0]],
    })
    .update('image', {
      ...basicSchema.spec.nodes.get('image'),
      // Host-supplied JSON skips parseDOM, so unsafe sources are dropped at render too (R9).
      toDOM: (node) => {
        const { src, alt, title } = node.attrs
        return ['img', { src: isSafeRichUrl(str(src)) ? src : null, alt, title }]
      },
      parseDOM: [
        {
          tag: 'img[src]',
          getAttrs(dom) {
            const el = dom as HTMLElement
            const src = el.getAttribute('src') ?? ''
            if (!isSafeRichUrl(src)) return false
            return {
              src,
              title: el.getAttribute('title'),
              alt: el.getAttribute('alt'),
            }
          },
        },
      ],
    })

  for (const spec of preservedTypes) {
    nodes = nodes.addToEnd(spec.type, preservedNodeSpec(spec))
  }

  const baseLink = basicSchema.spec.marks.get('link') as MarkSpec
  const marks = basicSchema.spec.marks.update('link', {
    ...baseLink,
    toDOM: (mark) => {
      const { href, title } = mark.attrs
      return ['a', { href: isSafeRichUrl(str(href)) ? href : null, title }, 0]
    },
    parseDOM: [
      {
        tag: 'a[href]',
        getAttrs(dom) {
          const el = dom as HTMLElement
          const href = el.getAttribute('href') ?? ''
          if (!isSafeRichUrl(href)) return false
          return {
            href,
            title: el.getAttribute('title'),
          }
        },
      },
    ],
  })

  return new Schema({ nodes, marks })
}

/** Parse and normalize a raw JSON doc against the schema, falling back to an empty paragraph doc. */
export function parseRichDoc(schema: Schema, raw: unknown): PMNode {
  if (isRecord(raw) && raw.type === 'doc') {
    try {
      const parsed = schema.nodeFromJSON(raw)
      if (parsed.childCount > 0) return parsed
    } catch {
      // Fall through to safe empty document.
    }
  }
  return schema.nodeFromJSON(EMPTY_RICH_DOC)
}

export function normalizeRichDoc(schema: Schema, raw: unknown): RichDocJSON {
  return parseRichDoc(schema, raw).toJSON() as RichDocJSON
}

/** Deterministic sequence signature of protected nodes (`type:id`) in top-level/nested order. */
export function preservedSignature(doc: PMNode, preservedNames: ReadonlySet<string>): string {
  const ids: string[] = []
  doc.descendants((node) => {
    if (preservedNames.has(node.type.name)) {
      ids.push(`${node.type.name}:${str(node.attrs.id)}`)
      return false
    }
    return true
  })
  return ids.join('\u001f')
}

function sanitizeFragment(fragment: Fragment, schema: Schema): Fragment {
  const linkMark = schema.marks.link
  const imageType = schema.nodes.image
  const out: PMNode[] = []
  fragment.forEach((child) => {
    if (child.type === imageType && !isSafeRichUrl(str(child.attrs.src))) {
      return
    }
    const safeMarks = child.marks.filter((m) => m.type !== linkMark || isSafeRichUrl(str(m.attrs.href)))
    const nextContent = child.content.size > 0 ? sanitizeFragment(child.content, schema) : child.content
    out.push(child.copy(nextContent).mark(safeMarks))
  })
  return Fragment.fromArray(out)
}

/** Strip unsafe `javascript:` / `data:` URLs from pasted links and images. */
export function sanitizePastedSlice(slice: Slice, schema: Schema): Slice {
  return new Slice(sanitizeFragment(slice.content, schema), slice.openStart, slice.openEnd)
}

/**
 * The ONE markdown renderer (chat + docs): Streamdown with lazy Shiki,
 * Mermaid and KaTeX. App code imports `@/markdown/LazyMarkdown`, never this
 * module, so Streamdown stays out of the entry.
 *
 *   <Markdown variant="chat" streaming={isStreaming}>{text}</Markdown>
 *   <Markdown variant="docs">{preprocessMkdocsMarkdown(md)}</Markdown>
 *
 * Security: both variants pass an explicit rehype list
 * `[raw, [sanitize, schema], ..., harden]`. rehype-sanitize must stay in it
 * (it is the real XSS barrier; Streamdown's harden is permissive). Never use
 * Streamdown's `allowedTags`: it rewrites blank lines inside the tag to
 * `<!---->` and corrupts fenced code. Extend the sanitize schema instead.
 */
import { memo, useId, useMemo, useState, useEffect, useSyncExternalStore, type ComponentType } from 'react'
import { Streamdown, defaultRehypePlugins, type PluginConfig, type StreamdownProps } from 'streamdown'
import { cn } from '@/lib/utils'
import { SHIKI_THEMES, chatMermaidPlugin, ensureMathPlugin, getMathPlugin, lazyCodePlugin, lazyMermaidPlugin, needsMath } from './streamdownPlugins'
import { getRawPlugin, loadRawPlugin, needsRaw, onRawPlugin } from './pluginLoaders'
import { normalizeTexDelimiters } from './texDelimiters'
import { ChatH1, ChatH2, ChatH3, ChatH4, ChatTd, ChatTh, ImageGate, ListOl, ListUl, MarkdownImage, PolicyLink } from './chatComponents'
import { ChatCode, DocsCode } from './CodeBlock'
import { DocsH1, DocsH2, DocsH3, DocsH4, DocsLink, DocsUl } from './docsComponents'
import { Admonition, MkdocsTab, MkdocsTabs } from './MkdocsBlocks'
import { IMAGE_GATE_TAG, rehypeImageGate } from './urlPolicy'
import { mermaidConfigFor, useThemeKey } from './themeStore'
import { useStreamingText } from './streamThrottle'
import { continueSplitLists } from './listNumbering'
import { rehypeFootnoteLabel } from './hast'
import { CHAT_CONTROLS, DOCS_CONTROLS } from './controls' // owner decision 9
import './markdown.css'

type Components = NonNullable<StreamdownProps['components']>

const CHAT_COMPONENTS = {
    a: PolicyLink,
    img: MarkdownImage,
    ul: ListUl,
    ol: ListOl,
    h1: ChatH1,
    h2: ChatH2,
    h3: ChatH3,
    h4: ChatH4,
    code: ChatCode, // long fences collapse; wrap and sideways-scroll cues (./CodeBlock)
    td: ChatTd, // short cells marked for one-line layout tables
    th: ChatTh,
    [IMAGE_GATE_TAG]: ImageGate,
} as unknown as Components

const DOCS_COMPONENTS = {
    a: DocsLink,
    img: MarkdownImage,
    ul: DocsUl,
    ol: ListOl,
    h1: DocsH1,
    h2: DocsH2,
    h3: DocsH3,
    h4: DocsH4,
    code: DocsCode,
    'aiui-admonition': Admonition,
    'aiui-tabs': MkdocsTabs,
    'aiui-tab': MkdocsTab,
} as unknown as Components
type Pluggable = NonNullable<StreamdownProps['rehypePlugins']>[number]
type Schema = {
    tagNames?: string[]
    attributes?: Record<string, unknown[]>
    protocols?: Record<string, string[]>
    [k: string]: unknown
}

// ── rehype pipelines ──
const [sanitizePlugin, baseSchema] = defaultRehypePlugins.sanitize as unknown as [Pluggable, Schema]

/**
 * Docs: Streamdown's schema plus the <aiui-*> blocks emitted by convertMkdocsBlocks, and table column widths (`width` and `span` are global attributes).
 * Images keep `noZoom` and the light/dark utility classes, <video> sources their `src` (docs/DocsMedia.tsx).
 */
const docsSchema: Schema = {
    ...baseSchema,
    tagNames: [...(baseSchema.tagNames ?? []), 'aiui-admonition', 'aiui-tabs', 'aiui-tab', 'colgroup', 'col'],
    attributes: {
        ...(baseSchema.attributes ?? {}),
        'aiui-admonition': ['type', 'title', 'collapsible'],
        'aiui-tab': ['title'],
        img: [
            ...(baseSchema.attributes?.img ?? []),
            'nozoom',
            ['loading', 'eager', 'lazy'],
            ['decoding', 'sync', 'async', 'auto'],
            ['fetchPriority', 'high', 'low', 'auto'],
            ['className', 'block', 'hidden', 'dark:block', 'dark:hidden'],
        ],
        source: [...(baseSchema.attributes?.source ?? []), 'src', 'type'],
    },
}

/** Chat: Streamdown's schema; `data:` and `blob:` image sources survive so the image gate can allow them. */
const chatSchema: Schema = {
    ...baseSchema,
    protocols: {
        ...(baseSchema.protocols ?? {}),
        src: [...(baseSchema.protocols?.src ?? []), 'data', 'blob'],
    },
}

const DOCS_REHYPE = [
    defaultRehypePlugins.raw,
    [sanitizePlugin, docsSchema],
    defaultRehypePlugins.harden,
] as StreamdownProps['rehypePlugins']

/** Element (or `*`) → attribute rules: a name, or `[name, ...allowed values]`. */
export type AllowedElements = Readonly<Record<string, readonly (string | readonly unknown[])[]>>
const allowedCache = new WeakMap<AllowedElements, StreamdownProps['rehypePlugins']>()

/**
 * The docs schema plus a page's own elements (the docs components table,
 * markdown/docsTags.ts) and attribute rules, which come first so they win over
 * the schema's own for the same attribute. Only `aiui-*` elements are added, and
 * never event handlers or `style`; sanitize still checks every URL attribute.
 * `before` runs on the page before the sanitizer (docs/docsClasses.ts).
 */
function docsRehypeWith(allow?: AllowedElements, before?: Pluggable): StreamdownProps['rehypePlugins'] {
    if (!allow) return DOCS_REHYPE
    if (!allowedCache.has(allow)) {
        const attributes = { ...docsSchema.attributes }
        for (const t in allow) attributes[t] = [...allow[t].filter((a) => !/^(on|style\b)/i.test(String(a))), ...(attributes[t] ?? [])]
        const tags = Object.keys(allow).filter((t) => t.startsWith('aiui-'))
        const schema = { ...docsSchema, tagNames: [...(docsSchema.tagNames ?? []), ...tags], attributes }
        allowedCache.set(allow, [defaultRehypePlugins.raw, ...(before ? [before] : []), [sanitizePlugin, schema], defaultRehypePlugins.harden] as StreamdownProps['rehypePlugins'])
    }
    return allowedCache.get(allow)
}

const CHAT_REHYPE = [
    defaultRehypePlugins.raw,
    [sanitizePlugin, chatSchema],
    rehypeImageGate, // after sanitize: off-origin images become click-to-load placeholders
    defaultRehypePlugins.harden,
] as StreamdownProps['rehypePlugins']


const LINKS_AS_ANCHORS = { enabled: false } // real <a>; policy lives in the `a` component

// ── typography (tokens only; text-base is the 15px body token) ──
// not-prose: Streamdown owns this subtree's typography. The docs article keeps
// the `prose` class only as the legacy plugins' "React owns this" marker
// (Content.tsx), and @tailwindcss/typography skips everything under not-prose.
const ROOT_CLASS = 'aiui-markdown not-prose min-w-0 break-words text-base leading-[1.55] text-foreground'
// Block framing (flat, not boxed), table and diagram controls: markdown.css.

const VARIANT_CLASS = {
    chat: 'aiui-markdown-chat space-y-3',
    docs: 'aiui-markdown-docs space-y-4',
} as const

function useMathPlugin(content: string, variant: 'chat' | 'docs') {
    const needs = needsMath(content, variant)
    const [math, setMath] = useState(() => getMathPlugin(variant))
    useEffect(() => {
        if (!needs || math) return
        let live = true
        ensureMathPlugin(variant).then(
            (m) => { if (live) setMath(m) },
            () => { /* raw $$ stays visible */ },
        )
        return () => { live = false }
    }, [needs, math, variant])
    return needs ? math : null
}

/**
 * Whether the HTML parser has loaded (rehypeRawGate.ts). Text that looks like
 * it has HTML starts the load; any text draws again once the parser is in, so
 * HTML the hint missed (the gate met it and started the load) still appears.
 */
const rawLoaded = () => getRawPlugin() !== null

function useRawPlugin(content: string): boolean {
    const ready = useSyncExternalStore(onRawPlugin, rawLoaded, rawLoaded)
    const needs = !ready && needsRaw(content)
    useEffect(() => {
        if (needs) loadRawPlugin().catch(() => { /* the HTML stays out */ })
    }, [needs])
    return ready
}

const MERMAID_FENCE = /(^|\n)\s*(```|~~~)\s*mermaid\b/i

/** Short stable hash so the theme key can travel as a data attribute (Streamdown's memo compares data-*). */
function hashKey(s: string): string {
    let h = 5381
    for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0
    return (h >>> 0).toString(36)
}

export interface MarkdownProps {
    children: string
    variant?: 'chat' | 'docs'
    /** chat: true while tokens are arriving (incomplete-markdown repair, caret); false renders the text as written. */
    streaming?: boolean
    className?: string
    /** Element overrides. Keep the object stable (module scope or useMemo). */
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    components?: Record<string, ComponentType<any>>
    /** docs: extra `aiui-*` elements the sanitizer keeps, element → attributes. Keep the object stable. */
    allowElements?: AllowedElements
    /** docs, with `allowElements`: a rehype plugin run before the sanitizer. Keep it stable. */
    beforeSanitize?: Pluggable
}

export const Markdown = memo(function Markdown({
    children, variant = 'chat', streaming = false, className, components, allowElements, beforeSanitize,
}: MarkdownProps) {
    const isDocs = variant === 'docs'
    const source = typeof children === 'string' ? children : String(children ?? '')
    // While streaming, updates are paced by their measured cost (a long fence
    // must not saturate the main thread) and deferred (streamThrottle.ts).
    const paced = useStreamingText(source, !isDocs && streaming)
    // Chat: steps split by code fences keep counting (1., 2., 3.), see listNumbering.ts.
    // `\(…\)` / `\[…\]` (LLM default) → `$$` so KaTeX renders them (texDelimiters.ts).
    const text = useMemo(() => normalizeTexDelimiters(isDocs ? paced : continueSplitLists(paced)), [paced, isDocs])
    const instanceId = useId()

    // Footnote ids are per renderer instance: with remark-rehype's default
    // prefix every message emitted user-content-fn-1, so a footnote link in
    // one message jumped to another message's note.
    const idPrefix = `user-content-${instanceId.replace(/[^\w-]/g, '')}-`
    const remarkRehypeOptions = useMemo(() => ({ clobberPrefix: idPrefix }), [idPrefix])
    // Once the HTML parser arrives, a new list (its blocks run again) and a
    // new data-* attribute (Streamdown's own memo compares data-*, not plugins).
    const rawReady = useRawPlugin(text)
    const rehypePlugins = useMemo(
        () => [...(isDocs ? docsRehypeWith(allowElements, beforeSanitize) : CHAT_REHYPE)!, [rehypeFootnoteLabel, idPrefix]] as StreamdownProps['rehypePlugins'],
        // eslint-disable-next-line react-hooks/exhaustive-deps -- rawReady only renews the list
        [isDocs, idPrefix, allowElements, beforeSanitize, rawReady],
    )

    const math = useMathPlugin(text, variant)
    // Chat diagrams are untrusted: their SVG is stripped of off-origin resources.
    const plugins = useMemo<PluginConfig>(
        () => ({ code: lazyCodePlugin, mermaid: isDocs ? lazyMermaidPlugin : chatMermaidPlugin, ...(math ? { math } : {}) }),
        [math, isDocs],
    )

    // Mermaid colours come from the live tokens; only documents with a diagram
    // subscribe to theme flips.
    const hasMermaid = MERMAID_FENCE.test(text)
    const themeKey = useThemeKey(hasMermaid)
    // Mermaid diagrams have a fullscreen view in both chat and docs: give it modal focus handling.
    useEffect(() => {
        if (hasMermaid) void import('./mermaidFullscreen').then((m) => m.installMermaidFullscreenFocus(), () => undefined)
    }, [hasMermaid])
    const mermaid = useMemo(
        () => (hasMermaid ? { config: mermaidConfigFor(themeKey) } : undefined),
        [hasMermaid, themeKey],
    )

    const merged = useMemo<Components>(
        () => ({ ...(isDocs ? DOCS_COMPONENTS : CHAT_COMPONENTS), ...(components ?? {}) }) as Components,
        [isDocs, components],
    )

    return (
        <Streamdown
            className={cn(ROOT_CLASS, VARIANT_CLASS[variant], className)}
            data-aiui-theme={hasMermaid ? hashKey(themeKey) : undefined}
            data-aiui-html={rawReady ? 'parsed' : undefined}
            mode={isDocs ? 'static' : 'streaming'}
            // Per-block direction: Arabic / Hebrew paragraphs render right to
            // left with their punctuation in place; code stays left to right.
            dir="auto"
            isAnimating={!isDocs && streaming}
            // Repair only while tokens arrive: a finished message is shown as
            // written. (remend corrupts some complete text, e.g. it appends
            // '***' after the closing fence of a reply with '****' in it.)
            parseIncompleteMarkdown={!isDocs && streaming}
            caret={!isDocs && streaming ? 'block' : undefined}
            plugins={plugins}
            shikiTheme={SHIKI_THEMES}
            mermaid={mermaid}
            remarkRehypeOptions={remarkRehypeOptions}
            rehypePlugins={rehypePlugins}
            components={merged}
            linkSafety={LINKS_AS_ANCHORS}
            lineNumbers={false}
            // Chat: no inner scroll box; a long fence collapses instead (./CodeBlock).
            codeBlockMaxHeight={0}
            tableMaxHeight={isDocs ? 0 : undefined}
            controls={isDocs ? DOCS_CONTROLS : CHAT_CONTROLS}
        >
            {text}
        </Streamdown>
    )
})

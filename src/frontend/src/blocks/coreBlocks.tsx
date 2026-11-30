/**
 * Core block renderers: React + design tokens for the `_components` types
 * page handlers use most (praisonaiui/ui.py; dashboard.js renderComponent*).
 * Media, navigation and overlay types (link, avatar, players, breadcrumb,
 * pagination, dialog, popover, ...) are in mediaBlocks.tsx. Other types
 * (a2ui_surface, ...) render through LegacyBlockFallback. `chart` is a lazy
 * chunk of its own (blocks/chart, with the chart library). `html` /
 * `html_embed` render in a sandboxed frame (./HtmlBlock).
 *
 * The page-template types (`board`, `gallery`, `list_detail`, `log_viewer`,
 * `code_editor`) render with components/page. Each is a lazy chunk, fetched
 * only when a page shows that block, so this chunk stays small.
 *
 * These are first-party contributions to the SDK block registry, not a
 * private table: the module registers every type with
 * `registerBlock(type, C, { fallback: true })` when the blocks chunk loads,
 * the call a plugin can make too. A plugin's plain `registerBlock` overrides
 * a core type, whichever loads first.
 *
 * Prop names follow the legacy dicts exactly, so existing page handlers work
 * unchanged. Text is always rendered as text or sanitised Markdown (never as
 * raw HTML).
 */
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ComponentType,
  type CSSProperties,
  type FormEvent,
  type JSX,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import { ChevronRight, CircleCheck, CircleX, Info, TriangleAlert, type LucideIcon } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import { retryableLazy } from '@/lib/retryableLazy'
import { cn } from '@/lib/utils'
import { Markdown } from '@/markdown/LazyMarkdown'
import { fenced } from '@/markdown/fence'
import type { ShellPage } from '@/sdk/manifest'
import { registerBlock, type BlockNode } from '@/sdk/registry'
import { BlockList } from './BlockRenderer'
import { DocViewer } from './DocViewer'
import { HtmlBlock } from './HtmlBlock'
import { InFrameContext, useBlockContext, useInFrame } from './context'
import { hrefLinkOnClick, pageLinkProps } from './mediaModel'
import { notify, type NotifyType } from '@/sdk/notify'
import { arr, display, hardBreaks, isRecord, num, safeUrl, str, toBlockNodes } from './normalize'
import { tabForKey } from './tabKeys'
import { LazySection, StatusBlock } from './pageBlocks'
import { LinkBlock, mediaBlocks } from './mediaBlocks'
import { collectFormValues, FIELD_MOUNT, fieldKey, INPUT_CHANGE, isSearchable, optionList } from './formState'
import { useFormSubmit } from './useFormSubmit'
import { TableBlock } from './table/DataTable'
import { benchmarkText, Sparkline, sparkValues } from './chart/spark'

export type CoreBlockProps = { node: BlockNode; page?: ShellPage }
type CoreBlock = ComponentType<CoreBlockProps>

function propsOf(node: BlockNode): Record<string, unknown> {
  return node.props ?? {}
}

/** Nested component list: `children` (normalised) or a legacy prop key. */
function childNodes(node: BlockNode, key?: string): BlockNode[] {
  if (Array.isArray(node.children)) return node.children
  return key ? toBlockNodes(arr(propsOf(node)[key])) : []
}

const FIELD_LABEL = 'text-sm font-medium text-foreground'
const META = 'text-xs text-muted-foreground'
// Auto-fitting tracks: as many equal columns as fit, stacking on narrow screens.
const AUTO_GRID = 'grid min-w-0 gap-4 grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))]'
// The frame of a top-level panel. Inside another panel it is dropped (see
// InFrameContext): one hairline per group, never card-in-card.
const FRAME = 'rounded-xl border border-border'

/** Children of a framed block render flat. */
function InFrame({ children }: { children: ReactNode }) {
  return <InFrameContext.Provider value={true}>{children}</InFrameContext.Provider>
}

// ── text ─────────────────────────────────────────────────────────────

function TextBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const text = str(p.content ?? p.text, typeof node.children === 'string' ? node.children : '')
  return <p className="min-w-0 whitespace-pre-wrap break-words text-base text-foreground">{text}</p>
}

function CaptionBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  return <p className={cn(META, 'min-w-0 break-words')}>{str(p.text ?? p.content)}</p>
}

const HEADING_SIZES = [
  'text-2xl font-semibold tracking-tight',
  'text-xl font-semibold tracking-tight',
  'text-lg font-semibold',
  'text-base font-semibold',
  'text-sm font-semibold',
  'text-sm font-medium text-muted-foreground',
]

function HeadingBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const level = Math.min(6, Math.max(1, Math.round(num(p.level, 2))))
  const Tag = `h${level}` as 'h1'
  return (
    <Tag className={cn('min-w-0 break-words text-foreground', HEADING_SIZES[level - 1])}>
      {str(p.text ?? p.content ?? p.title, typeof node.children === 'string' ? node.children : '')}
    </Tag>
  )
}

function MarkdownBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const content = str(p.content ?? p.text, typeof node.children === 'string' ? node.children : '')
  if (p.toc || str(p.title)) {
    return <DocViewer content={content} title={str(p.title) || undefined} toc={Boolean(p.toc)} />
  }
  return <Markdown variant="docs" className="min-w-0">{content}</Markdown>
}

function CodeBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const code = str(p.code ?? p.content, typeof node.children === 'string' ? node.children : '')
  return (
    <div className="min-w-0" data-language={str(p.language)}>
      <Markdown variant="docs" className="min-w-0">{fenced(code, str(p.language))}</Markdown>
    </div>
  )
}

function JsonBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  let text: string
  try {
    text = JSON.stringify(p.data !== undefined ? p.data : { type: node.type, ...p }, null, 2)
  } catch {
    text = String(p.data)
  }
  return (
    <pre className="max-h-[28rem] min-w-0 overflow-auto rounded-lg bg-muted px-4 py-3 font-mono text-xs leading-relaxed text-foreground">
      {text}
    </pre>
  )
}

// ── panels and metrics ───────────────────────────────────────────────

function CardBlock({ node, page }: CoreBlockProps) {
  const p = propsOf(node)
  const title = str(p.title)
  const footer = str(p.footer)
  const kids = childNodes(node)
  const nested = useInFrame()
  return (
    <section
      data-nested={nested || undefined}
      className={cn('flex min-w-0 flex-col gap-1 text-card-foreground', !nested && FRAME, !nested && 'bg-card p-4')}
    >
      {title && <div className={cn(META, 'font-medium')}>{title}</div>}
      {p.value !== undefined && p.value !== null && (
        <div className="text-2xl font-semibold tabular-nums tracking-tight">{display(p.value)}</div>
      )}
      {footer && <div className={META}>{footer}</div>}
      {kids.length > 0 && (
        <div className="mt-2 flex min-w-0 flex-col gap-3">
          <InFrame>
            <BlockList nodes={kids} page={page} />
          </InFrame>
        </div>
      )}
    </section>
  )
}

function deltaTone(delta: unknown, mode: unknown): string {
  let sign = 0
  if (typeof delta === 'number') sign = Math.sign(delta)
  else if (typeof delta === 'string') sign = /^\s*[+↑]/.test(delta) ? 1 : /^\s*[-−↓]/.test(delta) ? -1 : 0
  if (mode === 'off' || sign === 0) return 'text-muted-foreground'
  if (mode === 'inverse') sign = -sign
  return sign > 0 ? 'text-success' : 'text-destructive'
}

function MetricBody({ p }: { p: Record<string, unknown> }) {
  const delta = p.delta
  const hasDelta = delta !== undefined && delta !== null && delta !== ''
  // A neutral note under the value ("median", "last 30 days"), never coloured.
  const caption = str(p.caption ?? p.help)
  const spark = sparkValues(p.sparkline)
  // "17x below median": the value against a benchmark, coloured like a delta.
  const bench = p.benchmark == null ? null : benchmarkText(p.value, p.benchmark, str(p.benchmark_label) || 'benchmark')
  return (
    <>
      <div className={cn(META, 'truncate')}>{str(p.label ?? p.title)}</div>
      <div className="text-2xl font-semibold tabular-nums tracking-tight text-foreground">{display(p.value)}</div>
      {hasDelta && <div className={cn('text-xs font-medium tabular-nums', deltaTone(delta, p.delta_color))}>{display(delta)}</div>}
      {bench && (
        <div className={cn('text-xs font-medium tabular-nums', deltaTone(bench.sign, p.delta_color))} data-slot="metric-benchmark">
          {bench.text}
          {bench.sign !== 0 && <span className="font-normal text-muted-foreground">{` (${display(p.benchmark)})`}</span>}
        </div>
      )}
      {spark.length > 0 && <div className="mt-1"><Sparkline values={spark} height={28} label={`${str(p.label ?? p.title) || 'Value'} trend`} /></div>}
      {caption && <div className={cn(META, 'break-words')} data-slot="metric-caption">{caption}</div>}
    </>
  )
}

function MetricBlock({ node }: CoreBlockProps) {
  const nested = useInFrame()
  return (
    <div data-nested={nested || undefined} className={cn('flex min-w-0 flex-col gap-1', !nested && FRAME, !nested && 'p-4')}>
      <MetricBody p={propsOf(node)} />
    </div>
  )
}

/** One panel, cells separated by hairlines (gap-px over the border colour). */
function StatGroupBlock({ node }: CoreBlockProps) {
  const stats = arr(propsOf(node).stats).filter(isRecord)
  const nested = useInFrame()
  if (stats.length === 0) return null
  if (nested) {
    return (
      <div data-nested className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(min(100%,10rem),1fr))] gap-4">
        {stats.map((s, i) => (
          <div key={i} className="flex min-w-0 flex-col gap-1">
            <MetricBody p={s} />
          </div>
        ))}
      </div>
    )
  }
  return (
    <div className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(min(100%,10rem),1fr))] gap-px overflow-hidden rounded-xl border border-border bg-border">
      {stats.map((s, i) => (
        <div key={i} className="flex min-w-0 flex-col gap-1 bg-background p-4">
          <MetricBody p={s} />
        </div>
      ))}
    </div>
  )
}

function ProgressBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const max = num(p.max_value ?? p.max, 100) || 100
  const pct = Math.round(Math.min(100, Math.max(0, (num(p.value, 0) / max) * 100)))
  const label = str(p.label)
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <div className="flex items-baseline justify-between gap-3 text-xs">
        <span className="truncate text-foreground">{label}</span>
        <span className="tabular-nums text-muted-foreground">{pct}%</span>
      </div>
      <div
        role="progressbar"
        aria-label={label || 'Progress'}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        className="h-1.5 overflow-hidden rounded-full bg-secondary"
      >
        <div
          className="h-full rounded-full bg-primary transition-[width] duration-150 motion-reduce:transition-none"
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  )
}

// ── layout ───────────────────────────────────────────────────────────

function ColumnsBlock({ node, page }: CoreBlockProps) {
  const p = propsOf(node)
  const kids = Array.isArray(node.children) ? node.children : toBlockNodes(arr(p.columns))
  return (
    <div className={AUTO_GRID}>
      {kids.map((child, i) => (
        <div key={i} className="flex min-w-0 flex-col gap-4">
          <BlockList nodes={[child]} page={page} />
        </div>
      ))}
    </div>
  )
}

function RowBlock({ node, page }: CoreBlockProps) {
  return (
    <div className="flex min-w-0 flex-wrap items-start gap-4">
      <BlockList nodes={childNodes(node, 'items')} page={page} />
    </div>
  )
}

function ContainerBlock({ node, page }: CoreBlockProps) {
  const title = str(propsOf(node).title)
  return (
    <section className="flex min-w-0 flex-col gap-4">
      {title && <h3 className="text-base font-semibold text-foreground">{title}</h3>}
      <BlockList nodes={childNodes(node)} page={page} />
    </section>
  )
}

function SeparatorBlock({ node }: CoreBlockProps) {
  const text = str(propsOf(node).text)
  if (!text) return <hr className="my-1 border-0 border-t border-border" />
  return (
    <div role="separator" className={cn(META, 'flex items-center gap-3')}>
      <span className="h-px flex-1 bg-border" />
      <span>{text}</span>
      <span className="h-px flex-1 bg-border" />
    </div>
  )
}

/** A lazy item (`tabs(lazy=True)`, no `children`) → its key (`load`, else `label`). */
function lazyKey(item: Record<string, unknown>, lazy: boolean): string {
  if (!lazy || Array.isArray(item.children)) return ''
  return str(item.load) || str(item.label)
}

function TabsBlock({ node, page }: CoreBlockProps) {
  const lazy = propsOf(node).lazy === true
  const items = arr(propsOf(node).items).filter(isRecord)
  const [active, setActive] = useState(0)
  const id = useId()
  if (items.length === 0) return null
  const current = Math.min(active, items.length - 1)
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const next = tabForKey(e.key, current, items.length)
    if (next === null) return
    e.preventDefault()
    setActive(next)
    document.getElementById(`${id}-tab-${next}`)?.focus()
  }
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div role="tablist" className="flex min-w-0 gap-1 overflow-x-auto border-b border-border" onKeyDown={onKeyDown}>
        {items.map((item, i) => (
          <button
            key={i}
            type="button"
            role="tab"
            id={`${id}-tab-${i}`}
            aria-selected={i === current}
            aria-controls={`${id}-panel-${i}`}
            tabIndex={i === current ? 0 : -1}
            onClick={() => setActive(i)}
            className={cn(
              '-mb-px h-9 shrink-0 whitespace-nowrap rounded-t-md border-b-2 px-3 text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring',
              i === current ? 'border-primary text-foreground' : 'border-transparent text-muted-foreground hover:text-foreground',
            )}
          >
            {str(item.label, `Tab ${i + 1}`)}
          </button>
        ))}
      </div>
      {items.map((item, i) => (
        <div
          key={i}
          role="tabpanel"
          id={`${id}-panel-${i}`}
          aria-labelledby={`${id}-tab-${i}`}
          hidden={i !== current}
          className="flex min-w-0 flex-col gap-4"
        >
          {lazyKey(item, lazy) ? (
            <LazySection loadKey={lazyKey(item, lazy)} open={i === current} page={page} />
          ) : (
            <BlockList nodes={toBlockNodes(arr(item.children))} page={page} />
          )}
        </div>
      ))}
    </div>
  )
}

function Disclosure({
  title,
  open,
  children,
  className,
  onToggle,
}: {
  title: string
  open?: boolean
  children: JSX.Element | JSX.Element[] | null
  className?: string
  onToggle?: (open: boolean) => void
}) {
  return (
    <details
      open={open}
      className={cn('group min-w-0', className)}
      onToggle={onToggle && ((e) => onToggle(e.currentTarget.open))}
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded-lg px-4 py-3 text-sm font-medium text-foreground outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden
          className="size-4 shrink-0 text-muted-foreground transition-transform duration-100 group-open:rotate-90 motion-reduce:transition-none"
        />
        <span className="min-w-0 truncate">{title}</span>
      </summary>
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4 pt-1">{children}</div>
    </details>
  )
}

function ExpanderBlock({ node, page }: CoreBlockProps) {
  const p = propsOf(node)
  const nested = useInFrame()
  const load = p.lazy === true ? str(p.load) || str(p.title) : ''
  const [open, setOpen] = useState(p.expanded === true)
  return (
    <Disclosure
      title={str(p.title)}
      open={p.expanded === true}
      className={nested ? undefined : FRAME}
      onToggle={load ? setOpen : undefined}
    >
      <InFrame>
        {load ? <LazySection loadKey={load} open={open} page={page} /> : <BlockList nodes={childNodes(node)} page={page} />}
      </InFrame>
    </Disclosure>
  )
}

function AccordionBlock({ node, page }: CoreBlockProps) {
  const items = arr(propsOf(node).items).filter(isRecord)
  const nested = useInFrame()
  if (items.length === 0) return null
  return (
    <div data-nested={nested || undefined} className={cn('min-w-0 divide-y divide-border', !nested && FRAME)}>
      {items.map((item, i) => (
        <Disclosure key={i} title={str(item.title)}>
          {typeof item.content === 'string' || typeof item.content === 'number' ? (
            <p className="whitespace-pre-wrap text-base text-foreground">{str(item.content)}</p>
          ) : (
            <InFrame>
              <BlockList nodes={toBlockNodes(arr(item.children ?? item.content))} page={page} />
            </InFrame>
          )}
        </Disclosure>
      ))}
    </div>
  )
}

// ── data ─────────────────────────────────────────────────────────────

// `table`: blocks/table/DataTable.tsx (typed cells, sorting, search, paging, row detail).

function KeyValueBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const items = arr(p.items).filter(isRecord)
  const title = str(p.title)
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {title && <div className="text-sm font-semibold text-foreground">{title}</div>}
      <dl className="min-w-0 divide-y divide-border">
        {items.map((item, i) => (
          <div key={i} className="flex items-baseline justify-between gap-4 py-2 text-sm">
            <dt className="shrink-0 text-muted-foreground">{str(item.label ?? item.key)}</dt>
            <dd className="min-w-0 break-words text-right font-medium tabular-nums text-foreground">{display(item.value)}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

/** `list`: strings → bullet list; `{label, value}` → key/value rows; components → stack. */
function ListBlock({ node, page }: CoreBlockProps) {
  const p = propsOf(node)
  const items = arr(p.items)
  if (items.length > 0 && items.every((it) => isRecord(it) && typeof it.type === 'string')) {
    return (
      <div className="flex min-w-0 flex-col gap-3">
        <BlockList nodes={toBlockNodes(items)} page={page} />
      </div>
    )
  }
  if (items.length > 0 && items.every((it) => isRecord(it) && ('label' in it || 'key' in it))) {
    return <KeyValueBlock node={node} />
  }
  const ordered = p.ordered === true
  const Tag = ordered ? 'ol' : 'ul'
  return (
    <Tag
      className={cn(
        'min-w-0 space-y-1 pl-5 text-base text-foreground marker:text-muted-foreground',
        ordered ? 'list-decimal' : 'list-disc',
      )}
    >
      {items.map((it, i) => (
        <li key={i} className="break-words">
          {display(it)}
        </li>
      ))}
    </Tag>
  )
}

// ── status ───────────────────────────────────────────────────────────

const BADGE_VARIANTS = new Set(['default', 'secondary', 'destructive', 'outline'])

function BadgeBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const v = str(p.variant, 'default')
  const variant = (BADGE_VARIANTS.has(v) ? v : v === 'error' ? 'destructive' : 'secondary') as
    | 'default'
    | 'secondary'
    | 'destructive'
    | 'outline'
  return (
    <div className="min-w-0">
      <Badge variant={variant}>{str(p.text ?? p.label)}</Badge>
    </div>
  )
}

type Tone = 'info' | 'success' | 'warning' | 'error'
const TONES: Record<Tone, { icon: LucideIcon; frame: string; icon_: string }> = {
  info: { icon: Info, frame: 'border-info/30 bg-info/10', icon_: 'text-info' },
  success: { icon: CircleCheck, frame: 'border-success/30 bg-success/10', icon_: 'text-success' },
  warning: { icon: TriangleAlert, frame: 'border-warning/30 bg-warning/10', icon_: 'text-warning' },
  error: { icon: CircleX, frame: 'border-destructive/30 bg-destructive/10', icon_: 'text-destructive' },
}

function toneOf(v: unknown): Tone {
  const s = str(v, 'info')
  if (s === 'danger' || s === 'destructive') return 'error'
  return s in TONES ? (s as Tone) : 'info'
}

function Callout({ tone, title, body }: { tone: Tone; title: string; body: string }) {
  const t = TONES[tone]
  const Icon = t.icon
  return (
    <div
      role={tone === 'error' || tone === 'warning' ? 'alert' : 'status'}
      data-tone={tone}
      className={cn('flex min-w-0 gap-3 rounded-lg border px-4 py-3 text-sm', t.frame)}
    >
      <Icon aria-hidden className={cn('mt-0.5 size-4 shrink-0', t.icon_)} />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        {title && <div className="font-medium text-foreground">{title}</div>}
        {body && (
          // Sanitised Markdown (lists, bold, links); single newlines still break.
          <Markdown variant="chat" className="min-w-0 space-y-2 text-sm leading-normal text-foreground/80">
            {hardBreaks(body)}
          </Markdown>
        )}
      </div>
    </div>
  )
}

function AlertBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  return <Callout tone={toneOf(p.variant)} title={str(p.title)} body={str(p.message ?? p.content)} />
}

function CalloutBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  return <Callout tone={toneOf(p.variant)} title={str(p.title)} body={str(p.content ?? p.message)} />
}

function EmptyBlock({ node }: CoreBlockProps) {
  return (
    <div className="flex min-w-0 items-center justify-center rounded-xl border border-dashed border-border px-6 py-10 text-center text-sm text-muted-foreground">
      {str(propsOf(node).text, 'No data available')}
    </div>
  )
}

function SpinnerBlock({ node }: CoreBlockProps) {
  const text = str(propsOf(node).text)
  return (
    <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <Spinner aria-hidden role={undefined} />
      <span className={text ? undefined : 'sr-only'}>{text || 'Loading'}</span>
    </div>
  )
}

function SkeletonBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const variant = str(p.variant, 'text')
  const style: CSSProperties = {}
  if (typeof p.width === 'string' || typeof p.width === 'number') style.width = p.width
  if (typeof p.height === 'string' || typeof p.height === 'number') style.height = p.height
  return (
    <Skeleton
      aria-hidden
      style={style}
      className={cn(variant === 'circle' ? 'size-10 rounded-full' : variant === 'rect' ? 'h-24 w-full' : 'h-4 w-full')}
    />
  )
}

/** `toast` blocks show a notification once when rendered (legacy parity). */
function ToastBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const message = str(p.message)
  const v = str(p.variant, 'info')
  const kind: NotifyType = v === 'success' || v === 'warning' || v === 'error' ? v : 'info'
  useEffect(() => {
    // A stable id makes the StrictMode double effect a single toast.
    if (message) void notify(message, { type: kind, id: `aiui-block-toast:${kind}:${message}` })
  }, [kind, message])
  return null
}

// ── media and links ──────────────────────────────────────────────────

function ImageBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const caption = str(p.caption)
  const width = str(p.width)
  const src = safeUrl(p.src ?? p.url, 'image')
  if (!src) return caption ? <p className={META}>{caption}</p> : null
  return (
    <figure className="m-0 flex min-w-0 flex-col gap-2">
      <img
        src={src}
        alt={str(p.alt)}
        loading="lazy"
        decoding="async"
        className="h-auto max-w-full rounded-lg"
        style={width ? { width } : undefined}
      />
      {caption && <figcaption className={META}>{caption}</figcaption>}
    </figure>
  )
}

// ── actions ──────────────────────────────────────────────────────────

const BUTTON_VARIANTS = new Set(['default', 'destructive', 'outline', 'secondary', 'ghost', 'link'])
type ButtonVariant = 'default' | 'destructive' | 'outline' | 'secondary' | 'ghost' | 'link'

/** `primary` → the filled default; no variant → outline (the legacy plain button). */
function buttonVariant(v: unknown): ButtonVariant {
  const s = str(v)
  if (s === 'primary') return 'default'
  return BUTTON_VARIANTS.has(s) ? (s as ButtonVariant) : 'outline'
}

/**
 * A button. `action` (string) POSTs `{...payload, action}` to the page's
 * action endpoint; `href` makes it a link. Without either it is inert, as on
 * the legacy dashboard.
 */
function ActionButton({ spec }: { spec: Record<string, unknown> }) {
  const ctx = useBlockContext()
  const [busy, setBusy] = useState(false)
  const label = str(spec.label ?? spec.text, 'Button')
  const variant = buttonVariant(spec.variant)
  const page = str(spec.page)
  if (page) {
    const attrs = pageLinkProps(page, isRecord(spec.params) ? spec.params : undefined)
    return (
      <Button asChild size="sm" variant={variant}>
        <a {...attrs}>{label}</a>
      </Button>
    )
  }
  const href = safeUrl(spec.href)
  if (href) {
    const external = spec.external === true
    return (
      <Button asChild size="sm" variant={variant}>
        <a
          href={href}
          target={external ? '_blank' : undefined}
          rel={external ? 'noopener noreferrer' : undefined}
          onClick={external ? undefined : hrefLinkOnClick(href)}
        >
          {label}
        </a>
      </Button>
    )
  }
  const action = str(spec.action)
  const onClick = action
    ? async () => {
        setBusy(true)
        try {
          const payload = isRecord(spec.payload) ? spec.payload : {}
          await ctx.runAction({ body: { ...payload, action }, label })
        } finally {
          setBusy(false)
        }
      }
    : undefined
  return (
    <Button
      type="button"
      size="sm"
      variant={variant}
      disabled={busy || spec.disabled === true}
      aria-busy={busy || undefined}
      data-action={action || undefined}
      onClick={onClick}
    >
      {busy && <Spinner aria-hidden role={undefined} />}
      {label}
    </Button>
  )
}

function ButtonBlock({ node }: CoreBlockProps) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <ActionButton spec={propsOf(node)} />
    </div>
  )
}

function ButtonGroupBlock({ node }: CoreBlockProps) {
  const buttons = arr(propsOf(node).buttons).filter(isRecord)
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      {buttons.map((b, i) => (
        <ActionButton key={i} spec={b} />
      ))}
    </div>
  )
}

// ── forms ────────────────────────────────────────────────────────────

// Shared with tests and the filter inputs (formState.ts).
// eslint-disable-next-line react-refresh/only-export-components
export { collectFormValues } from './formState'

interface FormActionSpec {
  id: string
  label: string
  variant: 'default' | 'secondary' | 'outline' | 'destructive' | 'ghost'
  disabled: boolean
  submit: boolean
}

function parseFormActions(raw: unknown): FormActionSpec[] {
  const out: FormActionSpec[] = []
  for (const entry of arr(raw)) {
    if (!isRecord(entry)) continue
    const id = str(entry.id || entry.action)
    const label = str(entry.label, id)
    if (!id || !label) continue
    const v = str(entry.variant, 'outline')
    out.push({
      id,
      label,
      variant: (v !== 'link' && BUTTON_VARIANTS.has(v) ? v : 'outline') as FormActionSpec['variant'],
      disabled: entry.disabled === true,
      submit: entry.submit === true,
    })
  }
  return out
}

/** `form` / `form_action`: posts every input by name; `submit_on_change` posts on each change. */
function FormBlock({ node, page }: CoreBlockProps) {
  const p = propsOf(node)
  const ctx = useBlockContext()
  const formAction = str(p.action)
  const submitLabel = str(p.submit_label, 'Submit')
  const namedActions = parseFormActions(p.actions)
  const primaryAction = namedActions.find((a) => a.submit) ?? namedActions[0]
  const baselineKey = p.baseline_key !== undefined ? String(p.baseline_key) : undefined

  const { formRef, busy, pendingAction, submit } = useFormSubmit(
    primaryAction?.label ?? submitLabel,
    p.submit_on_change === true,
    {
      method: str(p.method).toLowerCase() === 'get' ? 'get' : undefined,
      updateUrl: p.update_url === true,
    },
  )

  const baselineRef = useRef<string | null>(null)
  const emitState = useCallback(
    (nextBusy = busy, nextPending = pendingAction) => {
      if (!ctx.onFormState || !formRef.current) return
      const values = collectFormValues(formRef.current)
      const serialized = JSON.stringify(values)
      if (baselineRef.current === null) baselineRef.current = serialized
      ctx.onFormState({
        action: formAction,
        values,
        dirty: serialized !== baselineRef.current,
        busy: nextBusy,
        pendingAction: nextPending,
      })
    },
    [busy, ctx, formAction, formRef, pendingAction],
  )

  // Reset baseline on mount or when caller advances `baseline_key` (e.g. saved revision).
  useEffect(() => {
    const form = formRef.current
    if (!form || !ctx.onFormState) return
    baselineRef.current = JSON.stringify(collectFormValues(form))
    emitState()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentionally resets baseline on baselineKey change
  }, [baselineKey])

  // Subscribe to native input/change/reset events while an observer is attached.
  useEffect(() => {
    const form = formRef.current
    if (!form || !ctx.onFormState) return
    const onFieldEvent = () => emitState()
    // A lazy field (rich text, combobox) renders after the baseline was taken:
    // adopt its first value so returning to it reads clean, not dirty.
    const onFieldMount = (e: Event) => {
      const key = fieldKey(e.target as Element)
      if (!key || baselineRef.current === null) return
      const base = JSON.parse(baselineRef.current) as Record<string, unknown>
      if (key in base) return
      const now = collectFormValues(form)
      baselineRef.current = JSON.stringify(
        Object.fromEntries(Object.entries(now).map(([k, v]) => [k, k in base ? base[k] : v])),
      )
    }
    form.addEventListener(FIELD_MOUNT, onFieldMount)
    form.addEventListener('input', onFieldEvent)
    form.addEventListener('change', onFieldEvent)
    form.addEventListener('reset', onFieldEvent)
    form.addEventListener(INPUT_CHANGE, onFieldEvent)
    return () => {
      form.removeEventListener('input', onFieldEvent)
      form.removeEventListener('change', onFieldEvent)
      form.removeEventListener('reset', onFieldEvent)
      form.removeEventListener(INPUT_CHANGE, onFieldEvent)
      form.removeEventListener(FIELD_MOUNT, onFieldMount)
    }
  }, [ctx.onFormState, emitState, formRef])

  // Report busy/pendingAction transitions to the observer.
  useEffect(() => {
    if (!ctx.onFormState) return
    emitState(busy, pendingAction)
  }, [busy, ctx.onFormState, emitState, pendingAction])

  const triggerAction = (action?: FormActionSpec) => {
    if (action) {
      void submit({ action: action.id }, false, action.id, action.label)
      return
    }
    void submit(undefined, false, formAction || 'submit', submitLabel)
  }

  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (primaryAction) {
      if (primaryAction.disabled) return
      triggerAction(primaryAction)
      return
    }
    triggerAction()
  }

  return (
    <form ref={formRef} data-action={formAction || undefined} onSubmit={onSubmit} className="flex min-w-0 flex-col gap-4">
      <BlockList nodes={childNodes(node)} page={page} />
      {namedActions.length > 0 ? (
        <div className="flex min-w-0 flex-wrap items-center gap-2" data-aiui-form-actions="true">
          {namedActions.map((act) => {
            const isPrimary = act === primaryAction
            const isPending = busy && pendingAction === act.id
            return (
              <Button
                key={act.id}
                type={isPrimary ? 'submit' : 'button'}
                variant={act.variant}
                size="sm"
                disabled={busy || act.disabled}
                aria-busy={isPending || undefined}
                data-form-action={act.id}
                onClick={isPrimary ? undefined : () => triggerAction(act)}
              >
                {isPending && <Spinner aria-hidden role={undefined} />}
                {act.label}
              </Button>
            )
          })}
        </div>
      ) : (
        <div>
          <Button type="submit" size="sm" disabled={busy} aria-busy={busy || undefined}>
            {busy && <Spinner aria-hidden role={undefined} />}
            {submitLabel}
          </Button>
        </div>
      )}
    </form>
  )
}

function Field({ id, label, children }: { id: string; label: string; children: JSX.Element }) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      {label && (
        <label htmlFor={id} className={FIELD_LABEL}>
          {label}
        </label>
      )}
      {children}
    </div>
  )
}

function inputAttrs(p: Record<string, unknown>) {
  const label = str(p.label)
  return {
    name: str(p.name) || undefined,
    'data-label': label || undefined,
    'aria-label': label ? undefined : str(p.name) || undefined,
    'data-auto-submit': p.auto_submit === true ? '' : undefined,
  }
}

function TextInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const id = useId()
  const type = node.type === 'number_input' ? 'number' : node.type === 'date_input' ? 'date' : node.type === 'time_input' ? 'time' : 'text'
  return (
    <Field id={id} label={str(p.label)}>
      <Input
        id={id}
        type={type}
        defaultValue={str(p.value)}
        placeholder={str(p.placeholder) || undefined}
        min={type === 'number' && p.min_val !== undefined ? str(p.min_val) : undefined}
        max={type === 'number' && p.max_val !== undefined ? str(p.max_val) : undefined}
        step={type === 'number' && p.step !== undefined ? str(p.step) : undefined}
        {...inputAttrs(p)}
      />
    </Field>
  )
}

function TextareaInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const id = useId()
  return (
    <Field id={id} label={str(p.label)}>
      <Textarea
        id={id}
        rows={num(p.rows, 4)}
        defaultValue={str(p.value)}
        placeholder={str(p.placeholder) || undefined}
        {...inputAttrs(p)}
      />
    </Field>
  )
}

function SelectInputBlock({ node, page }: CoreBlockProps) {
  const p = propsOf(node)
  const id = useId()
  if (isSearchable(p)) return <SearchableSelect node={node} page={page} />
  return (
    <Field id={id} label={str(p.label)}>
      <select
        id={id}
        defaultValue={str(p.value)}
        // Matches the Input primitive (design system: 32px controls; 16px text
        // on small screens so iOS does not zoom on focus).
        className="h-8 w-full min-w-0 rounded-md border border-input bg-transparent px-2.5 text-[1rem] text-foreground outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 md:text-sm dark:bg-input/30 [&>option]:bg-popover [&>option]:text-popover-foreground"
        {...inputAttrs(p)}
      >
        {optionList(p.options).map((o, i) => (
          <option key={i} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </Field>
  )
}

function CheckboxInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  return (
    <label className="flex w-fit cursor-pointer items-center gap-2 text-sm text-foreground">
      <input type="checkbox" defaultChecked={p.checked === true} className="size-4 accent-primary" {...inputAttrs(p)} />
      {str(p.label)}
    </label>
  )
}

function SwitchInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  return (
    <label className="flex w-fit cursor-pointer items-center gap-2.5 text-sm text-foreground">
      <input type="checkbox" role="switch" defaultChecked={p.checked === true} className="peer sr-only" {...inputAttrs(p)} />
      <span
        aria-hidden
        className="relative h-5 w-9 shrink-0 rounded-full bg-input transition-colors duration-100 after:absolute after:left-0.5 after:top-0.5 after:size-4 after:rounded-full after:bg-background after:shadow-sm after:transition-transform after:duration-100 peer-checked:bg-primary peer-checked:after:translate-x-4 peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-background motion-reduce:transition-none motion-reduce:after:transition-none"
      />
      {str(p.label)}
    </label>
  )
}

function RadioInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const fallbackName = useId()
  const name = str(p.name) || `radio-${fallbackName}`
  const label = str(p.label)
  const value = str(p.value)
  return (
    <fieldset className="flex min-w-0 flex-col gap-2" data-auto-submit={p.auto_submit === true ? '' : undefined}>
      {label && <legend className={cn(FIELD_LABEL, 'mb-1.5')}>{label}</legend>}
      {optionList(p.options).map((o, i) => (
        <label key={i} className="flex w-fit cursor-pointer items-center gap-2 text-sm text-foreground">
          <input
            type="radio"
            name={name}
            value={o.value}
            defaultChecked={o.value === value}
            data-label={label || undefined}
            className="size-4 accent-primary"
          />
          {o.label}
        </label>
      ))}
    </fieldset>
  )
}

function SliderInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const id = useId()
  const [value, setValue] = useState(() => str(p.value, '0') || '0')
  return (
    <Field id={id} label={str(p.label)}>
      <div className="flex items-center gap-3">
        <input
          id={id}
          type="range"
          min={num(p.min_val, 0)}
          max={num(p.max_val, 100)}
          step={num(p.step, 1)}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          className="h-5 min-w-0 flex-1 accent-primary"
          {...inputAttrs(p)}
        />
        <output htmlFor={id} className="w-12 text-right text-sm tabular-nums text-foreground">
          {value}
        </output>
      </div>
    </Field>
  )
}

function ColorPickerInputBlock({ node }: CoreBlockProps) {
  const p = propsOf(node)
  const id = useId()
  const [value, setValue] = useState(() => str(p.value, '#000000') || '#000000')
  return (
    <Field id={id} label={str(p.label)}>
      <div className="flex items-center gap-2.5">
        <input
          id={id}
          type="color"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          className="h-8 w-10 cursor-pointer rounded-md border border-input bg-transparent p-0.5 outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
          {...inputAttrs(p)}
        />
        <output htmlFor={id} className="font-mono text-xs text-muted-foreground tabular-nums">
          {value}
        </output>
      </div>
    </Field>
  )
}

// ── page templates (components/page, DESIGN.md "Page templates") ─────

/** A template block: its own chunk, imported on first render (BlockRenderer suspends). */
function templateBlock(load: () => Promise<{ default: CoreBlock }>): CoreBlock {
  return retryableLazy<CoreBlockProps>(load)
}

const loadBoard = () => import('@/components/page/blocks/BoardBlock').then((m) => ({ default: m.BoardBlock }))
const loadGallery = () => import('@/components/page/blocks/GalleryBlock').then((m) => ({ default: m.GalleryBlock }))
const loadListDetail = () => import('@/components/page/blocks/ListDetailBlock').then((m) => ({ default: m.ListDetailBlock }))
const loadLogViewer = () => import('@/components/page/blocks/LogViewerBlock').then((m) => ({ default: m.LogViewerBlock }))
const loadCodeEditor = () => import('@/components/page/blocks/CodeEditorBlock').then((m) => ({ default: m.CodeEditorBlock }))
const loadChart = () => import('./chart/ChartBlock').then((m) => ({ default: m.ChartBlock }))
const loadPreviewFrame = () => import('./PreviewFrameBlock').then((m) => ({ default: m.PreviewFrameBlock }))
const loadRichText = () => import('./rich-text/RichTextInputBlock').then((m) => ({ default: m.RichTextInputBlock }))
const loadCombobox = () => import('./inputs/Combobox')
const loadFilterInputs = () => import('./inputs/FilterInputs')
const loadFileUpload = () => import('./inputs/FileUploadInput')
const loadRichBlocks = () => import('./RichBlocks')
const loadStudioBlocks = () => import('@/studio/StudioBlocks')

const BoardTemplate = templateBlock(loadBoard)
const GalleryTemplate = templateBlock(loadGallery)
const ListDetailTemplate = templateBlock(loadListDetail)
const LogViewerTemplate = templateBlock(loadLogViewer)
const CodeEditorTemplate = templateBlock(loadCodeEditor)
// The chart and rich-text libraries load with their own chunks only, never with the blocks chunk.
const ChartBlockLazy = templateBlock(loadChart)
const PreviewFrameLazy = templateBlock(loadPreviewFrame)
const RichTextInputLazy = templateBlock(loadRichText)

// Filter inputs (blocks/inputs): the combobox chunk carries cmdk + popover.
const SearchableSelect = templateBlock(() => loadCombobox().then((m) => ({ default: m.SearchableSelect })))
const MultiSelect = templateBlock(() => loadCombobox().then((m) => ({ default: m.MultiSelect })))
const TagsInput = templateBlock(() => loadFilterInputs().then((m) => ({ default: m.TagsInput })))
const DateRangeInput = templateBlock(() => loadFilterInputs().then((m) => ({ default: m.DateRangeInput })))
const SegmentedInput = templateBlock(() => loadFilterInputs().then((m) => ({ default: m.SegmentedInput })))
const FilterBar = templateBlock(() => loadFilterInputs().then((m) => ({ default: m.FilterBar })))
const FileUploadBlock = templateBlock(loadFileUpload)
// Rich compound blocks: one lazy dispatcher so coreBlocks / chat-route stays tiny.
const RichBlock = templateBlock(loadRichBlocks)
// Interactive studio blocks (sheet, whiteboard): one lazy dispatcher shared with chat & artifacts.
const StudioBlock = templateBlock(loadStudioBlocks)

const LAZY_PRELOADERS: Record<string, () => Promise<unknown>> = {
  board: loadBoard,
  gallery: loadGallery,
  list_detail: loadListDetail,
  log_viewer: loadLogViewer,
  code_editor: loadCodeEditor,
  chart: loadChart,
  preview_frame: loadPreviewFrame,
  rich_text_input: loadRichText,
  multiselect_input: loadCombobox,
  tags_input: loadFilterInputs,
  date_range_input: loadFilterInputs,
  segmented_input: loadFilterInputs,
  filter_bar: loadFilterInputs,
  file_upload: loadFileUpload,
  stepper: loadRichBlocks,
  timeline: loadRichBlocks,
  diff_viewer: loadRichBlocks,
  tree_view: loadRichBlocks,
  copy_field: loadRichBlocks,
  rating_input: loadRichBlocks,
  sheet: loadStudioBlocks,
  whiteboard: loadStudioBlocks,
}

/** Pre-warm lazy block chunks referenced by a docs `<ComponentPreview>` spec. */
// eslint-disable-next-line react-refresh/only-export-components -- preload helper
export function preloadCoreBlockTypes(types: Iterable<string>): Promise<void> {
  const jobs = new Set<() => Promise<unknown>>()
  for (const t of types) {
    const fn = LAZY_PRELOADERS[t]
    if (fn) jobs.add(fn)
  }
  if (jobs.size === 0) return Promise.resolve()
  return Promise.all([...jobs].map((fn) => fn().catch(() => undefined))).then(() => undefined)
}

/** Block type → renderer. Aliases share a component. */
const CORE: Record<string, CoreBlock> = {
  text: TextBlock,
  caption: CaptionBlock,
  header: HeadingBlock,
  heading: HeadingBlock,
  markdown_text: MarkdownBlock,
  markdown: MarkdownBlock,
  html: HtmlBlock,
  html_embed: HtmlBlock,
  preview_frame: PreviewFrameLazy,
  code_block: CodeBlock,
  code: CodeBlock,
  json_view: JsonBlock,
  json: JsonBlock,
  card: CardBlock,
  metric: MetricBlock,
  stat: MetricBlock,
  stat_group: StatGroupBlock,
  progress_bar: ProgressBlock,
  progress: ProgressBlock,
  columns: ColumnsBlock,
  grid: ColumnsBlock,
  row: RowBlock,
  container: ContainerBlock,
  separator: SeparatorBlock,
  divider: SeparatorBlock,
  tabs: TabsBlock,
  expander: ExpanderBlock,
  accordion: AccordionBlock,
  table: TableBlock,
  key_value_list: KeyValueBlock,
  list: ListBlock,
  badge: BadgeBlock,
  alert: AlertBlock,
  callout: CalloutBlock,
  empty: EmptyBlock,
  spinner: SpinnerBlock,
  skeleton: SkeletonBlock,
  toast: ToastBlock,
  image_display: ImageBlock,
  image: ImageBlock,
  link: LinkBlock,
  button: ButtonBlock,
  action: ButtonBlock,
  button_group: ButtonGroupBlock,
  form_action: FormBlock,
  form: FormBlock,
  text_input: TextInputBlock,
  number_input: TextInputBlock,
  date_input: TextInputBlock,
  time_input: TextInputBlock,
  textarea_input: TextareaInputBlock,
  rich_text_input: RichTextInputLazy,
  select_input: SelectInputBlock,
  checkbox_input: CheckboxInputBlock,
  switch_input: SwitchInputBlock,
  radio_input: RadioInputBlock,
  slider_input: SliderInputBlock,
  color_picker_input: ColorPickerInputBlock,
  multiselect_input: MultiSelect,
  tags_input: TagsInput,
  date_range_input: DateRangeInput,
  segmented_input: SegmentedInput,
  filter_bar: FilterBar,
  file_upload: FileUploadBlock,
  board: BoardTemplate,
  gallery: GalleryTemplate,
  list_detail: ListDetailTemplate,
  log_viewer: LogViewerTemplate,
  code_editor: CodeEditorTemplate,
  chart: ChartBlockLazy,
  status: StatusBlock,
  stepper: RichBlock,
  timeline: RichBlock,
  diff_viewer: RichBlock,
  tree_view: RichBlock,
  copy_field: RichBlock,
  rating_input: RichBlock,
  sheet: StudioBlock,
  whiteboard: StudioBlock,
  ...mediaBlocks(),
}

/** Own-property lookup (a type named "constructor" must not hit Object.prototype). */
// eslint-disable-next-line react-refresh/only-export-components -- registry lookup
export function getCoreBlock(type: string): CoreBlock | undefined {
  return Object.prototype.hasOwnProperty.call(CORE, type) ? CORE[type] : undefined
}

export const CORE_BLOCK_TYPES: readonly string[] = Object.freeze(Object.keys(CORE).sort())

/**
 * Put the core blocks into the SDK registry as fallbacks. A type something
 * else already registered is left alone. Idempotent.
 */
// eslint-disable-next-line react-refresh/only-export-components -- registration helper
export function registerCoreBlocks(): void {
  for (const type of CORE_BLOCK_TYPES) registerBlock(type, CORE[type], { fallback: true })
}

// Runs when the (lazy) blocks chunk is evaluated, so the boot bundle never
// carries these components.
registerCoreBlocks()

/**
 * `rich_text_input` block: lazy-loaded structured rich-text field for editorial
 * workflows. Connects directly to native FormBlock via `<HiddenValue json />`
 * (`data-aiui-json` + `aiui:input-change`), preserves focus across lazy load,
 * supports undo/redo, keyboard formatting, paste sanitization, and host-defined
 * protected blocks.
 */
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type JSX,
  type KeyboardEvent,
} from 'react'
import {
  Bold,
  Code,
  ImagePlus,
  Italic,
  Link2,
  List,
  ListOrdered,
  Quote,
  Redo2,
  RotateCw,
  Undo2,
  type LucideIcon,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'
import type { CoreBlockProps } from '../coreBlocks'
import { fieldOf, FIELD_LABEL } from '../inputs/fieldProps'
import { HiddenValue } from '../inputs/shared'
import { arr, isRecord, num, str } from '../normalize'
import { EMPTY_RICH_DOC, isSafeRichUrl, parsePreservedTypes, type RichDocJSON } from './schema'
import type { RichEditorHandle, RichToolbarState } from './prosemirrorEngine'
import './richText.css'

const DEFAULT_TOOLBAR = [
  'style',
  'bold',
  'italic',
  'code',
  'bullet_list',
  'ordered_list',
  'blockquote',
  'link',
  'image',
  'undo',
  'redo',
] as const

interface FormatAction {
  key: string
  command: string
  label: string
  icon: LucideIcon
  activeKey?: keyof Pick<RichToolbarState, 'bold' | 'italic' | 'code'>
  disabledWhen?: (s: RichToolbarState) => boolean
}

const FORMAT_ACTIONS: readonly FormatAction[] = [
  { key: 'bold', command: 'bold', label: 'Bold', icon: Bold, activeKey: 'bold' },
  { key: 'italic', command: 'italic', label: 'Italic', icon: Italic, activeKey: 'italic' },
  { key: 'code', command: 'code', label: 'Inline code', icon: Code, activeKey: 'code' },
  { key: 'bullet_list', command: 'bulletList', label: 'Bulleted list', icon: List },
  { key: 'ordered_list', command: 'orderedList', label: 'Numbered list', icon: ListOrdered },
  { key: 'blockquote', command: 'quote', label: 'Quote', icon: Quote },
  { key: 'undo', command: 'undo', label: 'Undo', icon: Undo2, disabledWhen: (s) => !s.canUndo },
  { key: 'redo', command: 'redo', label: 'Redo', icon: Redo2, disabledWhen: (s) => !s.canRedo },
]

const INITIAL_TOOLBAR: RichToolbarState = {
  blockType: 'paragraph',
  bold: false,
  italic: false,
  code: false,
  link: false,
  linkHref: '',
  canUndo: false,
  canRedo: false,
}

function initialDocOf(raw: unknown): RichDocJSON {
  if (isRecord(raw) && raw.type === 'doc') return raw as unknown as RichDocJSON
  return EMPTY_RICH_DOC
}

export function RichTextInputBlock({ node }: CoreBlockProps): JSX.Element {
  const p = node.props ?? {}
  const f = fieldOf(p)
  const labelId = useId()
  const styleLabelId = useId()
  const ariaLabel = f.label || f.name || 'Rich text'
  const disabled = p.disabled === true || p.read_only === true
  const preserveOrder = p.preserve_order !== false
  const placeholder = str(p.placeholder)
  const minHeight = num(p.min_height, 0)

  const preservedKey = JSON.stringify(p.preserved_types ?? null)
  // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by stable JSON string
  const preservedTypes = useMemo(() => parsePreservedTypes(p.preserved_types), [preservedKey])

  const toolbarSet = useMemo(() => {
    const raw = arr(p.toolbar).map((item) => str(item).trim()).filter(Boolean)
    return new Set<string>(raw.length > 0 ? raw : DEFAULT_TOOLBAR)
  }, [p.toolbar])

  const initialDoc = useMemo(() => initialDocOf(p.value), [p.value])
  const initialPropJson = useMemo(() => JSON.stringify(initialDoc), [initialDoc])

  const [doc, setDoc] = useState<RichDocJSON>(() => initialDoc)
  const [ready, setReady] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [toolbar, setToolbar] = useState<RichToolbarState>(INITIAL_TOOLBAR)
  const [mediaMode, setMediaMode] = useState<'link' | 'image' | ''>('')
  const [mediaUrl, setMediaUrl] = useState('')
  const [mediaLabel, setMediaLabel] = useState('')
  const [mediaError, setMediaError] = useState('')

  const sectionRef = useRef<HTMLElement | null>(null)
  const hostRef = useRef<HTMLDivElement | null>(null)
  const editorRef = useRef<RichEditorHandle | null>(null)
  const editableRef = useRef(!disabled)
  const lastPropJsonRef = useRef(initialPropJson)
  const initialDocRef = useRef(initialDoc)
  // Normalized JSON of the current baseline: an edit that returns to it (undo)
  // posts the raw prop again, so the form is clean instead of dirty.
  const baselineJsonRef = useRef('')
  editableRef.current = !disabled
  initialDocRef.current = initialDoc

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    let cancelled = false
    setLoadError('')
    setReady(false)

    void import('./prosemirrorEngine')
      .then(({ createRichEditor }) => {
        if (cancelled || !hostRef.current) return
        const hadFocus = Boolean(
          document.activeElement &&
            (document.activeElement === hostRef.current || sectionRef.current?.contains(document.activeElement)),
        )
        const instance = createRichEditor({
          host: hostRef.current,
          doc: initialDocRef.current,
          preservedTypes,
          preserveOrder,
          editable: editableRef.current,
          ariaLabel,
          placeholder,
          onChange: (nextDoc) =>
            setDoc(JSON.stringify(nextDoc) === baselineJsonRef.current ? initialDocRef.current : nextDoc),
          onStateChange: (nextState) => setToolbar(nextState),
        })
        editorRef.current = instance
        baselineJsonRef.current = JSON.stringify(instance.normalize(initialDocRef.current))
        setReady(true)
        if (hadFocus && editableRef.current) {
          instance.focus()
        }
      })
      .catch(() => {
        if (!cancelled) {
          setLoadError('The rich-text editor could not load. Retry to try again.')
        }
      })

    return () => {
      cancelled = true
      editorRef.current?.destroy()
      editorRef.current = null
    }
  }, [ariaLabel, attempt, placeholder, preserveOrder, preservedTypes])

  useEffect(() => {
    editorRef.current?.setEditable(!disabled)
  }, [disabled])

  // Sync external value resets (e.g. parent swaps record or canonicalizes after save)
  // without resetting active cursor when the document already matches.
  useEffect(() => {
    if (lastPropJsonRef.current === initialPropJson) return
    lastPropJsonRef.current = initialPropJson
    const instance = editorRef.current
    if (!instance) {
      setDoc(initialDoc)
      return
    }
    const normalized = instance.normalize(initialDoc)
    baselineJsonRef.current = JSON.stringify(normalized)
    if (baselineJsonRef.current !== JSON.stringify(instance.read())) instance.replace(normalized)
    setDoc(initialDoc)
  }, [initialDoc, initialPropJson])

  const openMedia = useCallback(
    (kind: 'link' | 'image') => {
      setMediaError('')
      if (mediaMode === kind) {
        setMediaMode('')
        return
      }
      setMediaMode(kind)
      setMediaUrl(kind === 'link' ? toolbar.linkHref : '')
      setMediaLabel('')
    },
    [mediaMode, toolbar.linkHref],
  )

  const applyMedia = useCallback(() => {
    const editor = editorRef.current
    if (!editor || !mediaMode) return
    const url = mediaUrl.trim()
    const text = mediaLabel.trim()
    if ((mediaMode === 'image' || url) && !isSafeRichUrl(url)) {
      setMediaError('Enter a valid http(s), mailto, tel, or relative URL.')
      return
    }
    if (!editor.command(mediaMode, url, text)) {
      setMediaError(
        mediaMode === 'link'
          ? 'Select text in the editor or enter link text.'
          : 'Enter a valid image URL.',
      )
      return
    }
    setMediaMode('')
    setMediaUrl('')
    setMediaLabel('')
    setMediaError('')
  }, [mediaLabel, mediaMode, mediaUrl])

  const onMediaKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      applyMedia()
    } else if (e.key === 'Escape') {
      e.preventDefault()
      setMediaMode('')
      setMediaError('')
    }
  }

  const hostStyle: CSSProperties | undefined =
    minHeight > 0 ? ({ '--aiui-rich-min-height': `${minHeight}px` } as CSSProperties) : undefined

  const controlsDisabled = !ready || disabled

  return (
    <section
      ref={sectionRef}
      aria-labelledby={f.label ? labelId : undefined}
      aria-label={f.label ? undefined : ariaLabel}
      data-aiui-rich-text="true"
      data-ready={ready ? 'true' : 'false'}
      data-auto-submit={f.autoSubmit}
      className="flex min-w-0 flex-col gap-1.5"
    >
      {f.label && (
        <span id={labelId} className={FIELD_LABEL}>
          {f.label}
        </span>
      )}
      <HiddenValue name={f.name} label={f.label} value={doc} json debounce />

      <div className="min-w-0 overflow-hidden rounded-lg border border-input bg-background focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50">
        <div
          role="toolbar"
          aria-label={`${ariaLabel} formatting`}
          className="flex min-w-0 flex-wrap items-center gap-1 border-b border-border bg-muted/40 px-2 py-1.5"
        >
          {toolbarSet.has('style') && (
            // Labelled by id, not aria-label: forms collect aria-labelled controls as fields.
            <select
              aria-labelledby={styleLabelId}
              disabled={controlsDisabled}
              value={toolbar.blockType}
              onChange={(e) => {
                const choice = e.target.value
                if (choice === 'paragraph') editorRef.current?.command('paragraph')
                else if (choice === 'code_block') editorRef.current?.command('codeBlock')
                else if (choice.startsWith('heading-')) {
                  editorRef.current?.command('heading', Number(choice.slice('heading-'.length)))
                }
              }}
              className="h-7 rounded-md border border-input bg-background px-2 text-xs text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
            >
              <option value="paragraph">Paragraph</option>
              <option value="heading-1">Heading 1</option>
              <option value="heading-2">Heading 2</option>
              <option value="heading-3">Heading 3</option>
              <option value="code_block">Code block</option>
            </select>
          )}
          {toolbarSet.has('style') && (
            <span id={styleLabelId} className="sr-only">
              Text style
            </span>
          )}

          {FORMAT_ACTIONS.filter((a) => toolbarSet.has(a.key)).map((act) => {
            const Icon = act.icon
            const pressed = act.activeKey ? toolbar[act.activeKey] : undefined
            const isDisabled = controlsDisabled || Boolean(act.disabledWhen?.(toolbar))
            return (
              <Button
                key={act.key}
                type="button"
                variant={pressed ? 'secondary' : 'ghost'}
                size="icon-sm"
                aria-label={act.label}
                aria-pressed={pressed}
                title={act.label}
                disabled={isDisabled}
                data-rich-command={act.command}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => editorRef.current?.command(act.command)}
              >
                <Icon aria-hidden className="size-3.5" />
              </Button>
            )
          })}

          {toolbarSet.has('link') && (
            <Button
              type="button"
              variant={mediaMode === 'link' || toolbar.link ? 'secondary' : 'ghost'}
              size="icon-sm"
              aria-label="Link"
              aria-expanded={mediaMode === 'link'}
              title="Link"
              disabled={controlsDisabled}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => openMedia('link')}
            >
              <Link2 aria-hidden className="size-3.5" />
            </Button>
          )}

          {toolbarSet.has('image') && (
            <Button
              type="button"
              variant={mediaMode === 'image' ? 'secondary' : 'ghost'}
              size="icon-sm"
              aria-label="Image"
              aria-expanded={mediaMode === 'image'}
              title="Image"
              disabled={controlsDisabled}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => openMedia('image')}
            >
              <ImagePlus aria-hidden className="size-3.5" />
            </Button>
          )}
        </div>

        {mediaMode && (
          <div
            role="region"
            aria-label={mediaMode === 'image' ? 'Insert image' : 'Edit link'}
            className="flex min-w-0 flex-wrap items-end gap-2 border-b border-border bg-muted/20 px-3 py-2"
          >
            <label className="aiui-rich-media-field flex flex-1 flex-col gap-1 text-xs font-medium text-foreground">
              {mediaMode === 'image' ? 'Image URL' : 'Link URL'}
              <Input
                type="text"
                inputMode="url"
                value={mediaUrl}
                onChange={(e) => setMediaUrl(e.target.value)}
                onKeyDown={onMediaKeyDown}
                placeholder="https://example.com"
                autoFocus
                className="h-8 text-xs"
              />
            </label>
            <label className="aiui-rich-media-field flex flex-1 flex-col gap-1 text-xs font-medium text-foreground">
              {mediaMode === 'image' ? 'Alternative text' : 'Link text'}
              <Input
                type="text"
                value={mediaLabel}
                onChange={(e) => setMediaLabel(e.target.value)}
                onKeyDown={onMediaKeyDown}
                className="h-8 text-xs"
              />
            </label>
            <div className="flex items-center gap-1.5">
              <Button type="button" size="sm" disabled={controlsDisabled} onClick={applyMedia}>
                {mediaMode === 'image' ? 'Insert image' : 'Apply link'}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setMediaMode('')
                  setMediaError('')
                }}
              >
                Cancel
              </Button>
            </div>
          </div>
        )}

        {mediaError && (
          <p role="alert" className="border-b border-border bg-destructive/10 px-3 py-1.5 text-xs text-destructive">
            {mediaError}
          </p>
        )}

        {loadError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-destructive/10 px-3 py-2 text-xs text-destructive"
          >
            <span>{loadError}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setAttempt((n) => n + 1)}
            >
              <RotateCw aria-hidden className="size-3.5" />
              Retry
            </Button>
          </div>
        )}

        {!ready && !loadError && (
          <p role="status" className="px-3.5 pt-3 text-sm text-muted-foreground">
            Preparing editor…
          </p>
        )}

        <div
          ref={hostRef}
          style={hostStyle}
          data-loading={!ready ? 'true' : undefined}
          tabIndex={ready || disabled ? undefined : 0}
          role={ready ? undefined : 'textbox'}
          aria-label={ready ? undefined : ariaLabel}
          aria-multiline={ready ? undefined : 'true'}
          aria-busy={!ready && !loadError ? 'true' : undefined}
          className={cn('aiui-rich-host min-w-0')}
        />
      </div>
    </section>
  )
}

/**
 * Lazy ProseMirror runtime for `rich_text_input`. Loaded on demand only when a
 * page renders a `rich_text_input` block (enforced by check-entry-closure).
 */
import { baseKeymap, setBlockType, toggleMark, wrapIn } from 'prosemirror-commands'
import { history, redo, redoDepth, undo, undoDepth } from 'prosemirror-history'
import { keymap } from 'prosemirror-keymap'
import { liftListItem, sinkListItem, splitListItem, wrapInList } from 'prosemirror-schema-list'
import { EditorState, Plugin, type Command } from 'prosemirror-state'
import { EditorView } from 'prosemirror-view'
import {
  buildRichSchema,
  isSafeRichUrl,
  normalizeRichDoc,
  parseRichDoc,
  preservedSignature,
  sanitizePastedSlice,
  type PreservedTypeSpec,
  type RichDocJSON,
} from './schema'

export interface RichToolbarState {
  blockType: string
  bold: boolean
  italic: boolean
  code: boolean
  link: boolean
  linkHref: string
  canUndo: boolean
  canRedo: boolean
}

export interface RichEditorOptions {
  host: HTMLElement
  doc: unknown
  preservedTypes: readonly PreservedTypeSpec[]
  preserveOrder: boolean
  editable: boolean
  ariaLabel: string
  placeholder: string
  onChange: (doc: RichDocJSON) => void
  onStateChange: (state: RichToolbarState) => void
}

export interface RichEditorHandle {
  read: () => RichDocJSON
  normalize: (doc: unknown) => RichDocJSON
  replace: (doc: unknown) => void
  setEditable: (editable: boolean) => void
  focus: () => void
  command: (name: string, ...args: unknown[]) => boolean
  destroy: () => void
}

function isMarkActive(state: EditorState, markName: string): boolean {
  const mark = state.schema.marks[markName]
  if (!mark) return false
  const { from, $from, to, empty } = state.selection
  if (empty) return Boolean(mark.isInSet(state.storedMarks || $from.marks()))
  return state.doc.rangeHasMark(from, to, mark)
}

function activeLinkHref(state: EditorState): string {
  const mark = state.schema.marks.link
  if (!mark) return ''
  const { $from } = state.selection
  const found = mark.isInSet(state.storedMarks || $from.marks())
  return typeof found?.attrs?.href === 'string' ? found.attrs.href : ''
}

function currentBlockType(state: EditorState): string {
  const parent = state.selection.$from.parent
  if (parent.type.name === 'heading') return `heading-${String(parent.attrs.level ?? 1)}`
  if (parent.type.name === 'code_block') return 'code_block'
  return 'paragraph'
}

function toolbarStateOf(state: EditorState): RichToolbarState {
  return {
    blockType: currentBlockType(state),
    bold: isMarkActive(state, 'strong'),
    italic: isMarkActive(state, 'em'),
    code: isMarkActive(state, 'code'),
    link: isMarkActive(state, 'link'),
    linkHref: activeLinkHref(state),
    canUndo: undoDepth(state) > 0,
    canRedo: redoDepth(state) > 0,
  }
}

export function createRichEditor(options: RichEditorOptions): RichEditorHandle {
  const richSchema = buildRichSchema(options.preservedTypes)
  const preservedNames = new Set(options.preservedTypes.map((p) => p.type))
  const { paragraph, heading, code_block, bullet_list, ordered_list, blockquote, list_item } = richSchema.nodes

  const applyLink = (address: string, label: string): Command => (state, dispatch) => {
    const mark = richSchema.marks.link
    const { from, to, empty } = state.selection
    const tr = state.tr.removeMark(from, to, mark)
    if (!address) {
      if (empty) tr.removeStoredMark(mark)
    } else {
      if (!isSafeRichUrl(address)) return false
      if (empty && label) {
        tr.replaceSelectionWith(richSchema.text(label, [mark.create({ href: address })]), false)
      } else if (!empty) {
        tr.addMark(from, to, mark.create({ href: address }))
      } else {
        return false
      }
    }
    dispatch?.(tr.scrollIntoView())
    return true
  }

  const insertImage = (address: string, alt: string): Command => (state, dispatch) => {
    if (!isSafeRichUrl(address)) return false
    const node = richSchema.nodes.image.create({ src: address, alt })
    dispatch?.(state.tr.replaceSelectionWith(node, false).scrollIntoView())
    return true
  }

  const commands: Record<string, Command> = {
    paragraph: setBlockType(paragraph),
    codeBlock: setBlockType(code_block),
    quote: wrapIn(blockquote),
    bulletList: wrapInList(bullet_list),
    orderedList: wrapInList(ordered_list),
    bold: toggleMark(richSchema.marks.strong),
    italic: toggleMark(richSchema.marks.em),
    code: toggleMark(richSchema.marks.code),
    undo,
    redo,
  }

  const plugins: Plugin[] = [
    history(),
    keymap({
      'Mod-b': commands.bold,
      'Mod-i': commands.italic,
      'Mod-`': commands.code,
      'Mod-z': undo,
      'Shift-Mod-z': redo,
      'Mod-y': redo,
      Enter: splitListItem(list_item),
      Tab: sinkListItem(list_item),
      'Shift-Tab': liftListItem(list_item),
    }),
    keymap(baseKeymap),
  ]

  if (options.preserveOrder) {
    plugins.push(
      new Plugin({
        filterTransaction(tr, state) {
          if (!tr.docChanged) return true
          return preservedSignature(tr.doc, preservedNames) === preservedSignature(state.doc, preservedNames)
        },
      }),
    )
  }

  const stateFor = (raw: unknown) => EditorState.create({ doc: parseRichDoc(richSchema, raw), plugins })
  let editable = options.editable

  const view = new EditorView(options.host, {
    state: stateFor(options.doc),
    attributes: {
      role: 'textbox',
      'aria-label': options.ariaLabel,
      'aria-multiline': 'true',
      ...(options.placeholder ? { 'data-placeholder': options.placeholder } : {}),
    },
    editable: () => editable,
    transformPasted: (slice) => sanitizePastedSlice(slice, richSchema),
    handleDOMEvents: {
      click(_view, event) {
        const target = event.target as HTMLElement | null
        if (!target?.closest('a')) return false
        event.preventDefault()
        return true
      },
    },
    dispatchTransaction(tr) {
      const next = view.state.apply(tr)
      view.updateState(next)
      options.onStateChange(toolbarStateOf(next))
      if (tr.docChanged) {
        options.onChange(next.doc.toJSON() as RichDocJSON)
      }
    },
  })

  options.onStateChange(toolbarStateOf(view.state))

  return {
    read: () => view.state.doc.toJSON() as RichDocJSON,
    normalize: (doc) => normalizeRichDoc(richSchema, doc),
    replace(doc) {
      const next = stateFor(doc)
      view.updateState(next)
      options.onStateChange(toolbarStateOf(next))
    },
    setEditable(next) {
      editable = next
      view.setProps({ editable: () => editable })
    },
    focus: () => view.focus(),
    command(name, ...args) {
      let action: Command | undefined = commands[name]
      if (name === 'heading') {
        const level = Math.min(6, Math.max(1, Number(args[0]) || 2))
        action = setBlockType(heading, { level })
      } else if (name === 'link') {
        action = applyLink(String(args[0] ?? ''), String(args[1] ?? ''))
      } else if (name === 'image') {
        action = insertImage(String(args[0] ?? ''), String(args[1] ?? ''))
      }
      const applied = Boolean(action?.(view.state, view.dispatch, view))
      view.focus()
      return applied
    },
    destroy: () => view.destroy(),
  }
}

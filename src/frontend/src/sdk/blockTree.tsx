/**
 * Lazy `<BlockTree>` wrapper for `@aiui/sdk`.
 *
 * Lets React plugins and custom layouts render any built-in or plugin-registered
 * `BlockNode` (or sibling array) without pulling `blocks/` into the shell boot
 * closure (R4, R10). Isolates chunk load failures behind an error boundary so
 * a broken or stale lazy chunk never crashes the host page.
 */
import { Component, Suspense, type ComponentType, type ErrorInfo, type JSX, type ReactNode } from 'react'
import { retryableLazy, retryFailedLazies } from '@/lib/retryableLazy'
import type { ShellPage } from './manifest'
import type { BlockNode } from './registry'

export interface BlockTreeAction {
  readonly body: Record<string, unknown>
  readonly label?: string
  readonly method?: 'get' | 'post'
  readonly updateUrl?: boolean
}

export interface BlockFormState {
  /** Form's configured `action` identifier (empty string when unset). */
  readonly action: string
  /** Current collected input values keyed by field `name`. */
  readonly values: Readonly<Record<string, unknown>>
  /** True when current values differ from the form's baseline values. */
  readonly dirty: boolean
  /** True while a submit or named action on this form is in flight. */
  readonly busy: boolean
  /** Active named action id while in flight, or `null` when idle. */
  readonly pendingAction: string | null
}

export interface BlockTreeProps {
  /** A single block node or an array of sibling block nodes to render. */
  node: BlockNode | readonly BlockNode[]
  /** Optional page descriptor passed to block renderers. */
  page?: ShellPage
  /**
   * Optional handler for interactive block actions (buttons, forms, row actions).
   * Return `false` to indicate the action did not succeed.
   */
  onAction?: (req: BlockTreeAction) => boolean | void | Promise<boolean | void>
  /**
   * Optional observer called when a native `form` block inside this tree mounts,
   * changes value, toggles dirty state, or starts/finishes a pending action.
   */
  onFormState?: (state: BlockFormState) => void
  /** Optional placeholder rendered while the lazy blocks engine loads. */
  fallback?: ReactNode
}

type InnerProps = Omit<BlockTreeProps, 'fallback'>

class BlockTreeBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  constructor(props: { fallback: ReactNode; children: ReactNode }) {
    super(props)
    retryFailedLazies()
  }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('[aiui sdk] BlockTree renderer failed to load', error, info.componentStack)
  }

  private retry = () => {
    retryFailedLazies()
    this.setState({ failed: false })
  }

  render() {
    if (!this.state.failed) return this.props.children
    if (this.props.fallback) return this.props.fallback
    return (
      <div
        role="alert"
        data-aiui-blocktree-error="true"
        className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-destructive/30 px-3 py-2 text-xs text-muted-foreground"
      >
        <span>Blocks renderer failed to load.</span>
        <button
          type="button"
          onClick={this.retry}
          className="shrink-0 rounded-md border border-border bg-background px-2 py-0.5 text-xs text-foreground"
        >
          Retry
        </button>
      </div>
    )
  }
}

/** Internal factory for deterministic unit tests (keeps the wrapper identity stable). */
// eslint-disable-next-line react-refresh/only-export-components -- internal test factory
export function createBlockTree(
  loader: () => Promise<{ default: ComponentType<InnerProps> }>,
): ComponentType<BlockTreeProps> {
  const LazyView = retryableLazy<InnerProps>(loader)
  return function BlockTreeHost({ fallback = null, ...props }: BlockTreeProps): JSX.Element {
    return (
      <BlockTreeBoundary fallback={fallback}>
        <Suspense fallback={fallback}>
          <LazyView {...props} />
        </Suspense>
      </BlockTreeBoundary>
    )
  }
}

export const BlockTree: ComponentType<BlockTreeProps> = createBlockTree(() =>
  import('@/blocks/BlockRenderer').then((m) => ({
    default: m.BlockTreeView as ComponentType<InnerProps>,
  })),
)

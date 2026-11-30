/**
 * Renders a BlockNode. Every React renderer, first-party included, comes from
 * the SDK block registry. Resolution order for `node.type`:
 *   1. a block registered with `registerBlock(type, C)` (plugins)
 *   2. a custom.js renderer (`window.aiui.registerComponent`), which also
 *      overrides core types on the legacy dashboard
 *   3. a block registered with `{ fallback: true }`: the core blocks
 *      (coreBlocks.tsx registers itself when this chunk loads)
 *   4. the legacy dashboard renderer (LegacyBlockFallback)
 * Each block is isolated by an error boundary: one broken block never takes
 * the page down.
 */
import {
  Component,
  createElement,
  Suspense,
  useEffect,
  useMemo,
  useRef,
  type ErrorInfo,
  type JSX,
  type ReactNode,
} from 'react'
import { CircleX } from 'lucide-react'
import { Skeleton } from '@/components/ui/skeleton'
import { retryFailedLazies } from '@/lib/retryableLazy'
import type { ShellPage } from '@/sdk/manifest'
import { getBlock, isFallbackBlock, useRegistryVersion, type BlockNode } from '@/sdk/registry'
import { BlockContext, type BlockActionRequest, type BlockContextValue, type BlockFormState } from './context'
// Side effect: registers the core blocks as fallbacks in the SDK registry.
import './coreBlocks'
import { hasLegacyCustomComponent, LegacyBlockFallback } from './LegacyBlockFallback'

export interface BlockRendererProps {
  node: BlockNode
  page?: ShellPage
}

interface BoundaryProps {
  type: string
  /** A new node (e.g. after an action replaced the tree) clears the error. */
  resetKey: unknown
  children: ReactNode
}

class BlockBoundary extends Component<BoundaryProps, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) }
  }

  componentDidUpdate(prev: BoundaryProps) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) {
      retryFailedLazies()
      this.setState({ error: null })
    }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.warn(`[aiui blocks] block '${this.props.type}' failed to render`, error, info.componentStack)
  }

  private retry = () => {
    retryFailedLazies()
    this.setState({ error: null })
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div
        role="alert"
        data-aiui-block-error={this.props.type}
        className="flex min-w-0 items-start gap-2 rounded-lg border border-destructive/30 px-3 py-2 text-xs text-muted-foreground"
      >
        <CircleX aria-hidden className="mt-0.5 size-4 shrink-0 text-destructive" />
        <span className="min-w-0 flex-1 break-words">
          Block <code className="font-mono">{this.props.type}</code> failed to render: {this.state.error.message}
        </span>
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

export function BlockRenderer({ node, page }: BlockRendererProps): JSX.Element {
  // Re-render when a plugin registers a block after this page painted.
  useRegistryVersion()
  const Registered = getBlock(node.type)
  let content: JSX.Element
  if (Registered && !(isFallbackBlock(node.type) && hasLegacyCustomComponent(node.type))) {
    // createElement: the component comes from a lookup table, not from render.
    content = (
      <Suspense fallback={<Skeleton className="h-16 w-full" />}>
        {createElement(Registered, { node, page })}
      </Suspense>
    )
  } else {
    // A custom.js renderer for a core type, or a type nothing is registered for.
    content = <LegacyBlockFallback node={node} />
  }
  return (
    <BlockBoundary type={node.type} resetKey={node}>
      {content}
    </BlockBoundary>
  )
}

/** A list of sibling blocks (no wrapper element). */
export function BlockList({ nodes, page }: { nodes: BlockNode[]; page?: ShellPage }): JSX.Element {
  return (
    <>
      {nodes.map((node, i) => (
        <BlockRenderer key={i} node={node} page={page} />
      ))}
    </>
  )
}

export interface BlockTreeViewProps {
  node: BlockNode | readonly BlockNode[]
  page?: ShellPage
  onAction?: (req: BlockActionRequest) => boolean | void | Promise<boolean | void>
  onFormState?: (state: BlockFormState) => void
}

/**
 * Standalone block tree host for `@aiui/sdk`'s lazy `<BlockTree>` component.
 * Wraps `BlockRenderer` / `BlockList` with a `BlockContext` wired to `onAction`.
 */
export function BlockTreeView({ node, page, onAction, onFormState }: BlockTreeViewProps): JSX.Element {
  const onActionRef = useRef(onAction)
  const onFormStateRef = useRef(onFormState)
  useEffect(() => {
    onActionRef.current = onAction
  }, [onAction])
  useEffect(() => {
    onFormStateRef.current = onFormState
  }, [onFormState])

  const ctx = useMemo<BlockContextValue>(
    () => ({
      page,
      async runAction(req) {
        const fn = onActionRef.current
        if (!fn) return false
        try {
          const result = await fn(req)
          return result !== false
        } catch (err) {
          console.warn('[aiui blocks] BlockTree onAction threw', err)
          return false
        }
      },
      onFormState(state) {
        const fn = onFormStateRef.current
        if (!fn) return
        try {
          fn(state)
        } catch (err) {
          console.warn('[aiui blocks] BlockTree onFormState threw', err)
        }
      },
    }),
    [page],
  )

  if (!node) return <></>

  return (
    <BlockContext.Provider value={ctx}>
      {Array.isArray(node) ? (
        <BlockList nodes={[...node]} page={page} />
      ) : (
        <BlockRenderer node={node as BlockNode} page={page} />
      )}
    </BlockContext.Provider>
  )
}

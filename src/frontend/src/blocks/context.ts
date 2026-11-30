import { createContext, useContext } from 'react'
import type { ShellPage } from '@/sdk/manifest'
import type { BlockNode } from '@/sdk/registry'

export interface BlockActionRequest {
  /** JSON body POSTed to the page's action endpoint. */
  body: Record<string, unknown>
  /** Label for notifications, e.g. the button text. */
  label?: string
  /** 'get': write `body` into the page URL and re-fetch the page data (no POST). */
  method?: 'get' | 'post'
  /** After a successful POST, also write `body` into the page URL. */
  updateUrl?: boolean
}

export interface BlockFormState {
  readonly action: string
  readonly values: Readonly<Record<string, unknown>>
  readonly dirty: boolean
  readonly busy: boolean
  readonly pendingAction: string | null
}

export interface BlockContextValue {
  page?: ShellPage
  /**
   * POST to the page's action endpoint. A response carrying a block tree
   * replaces the page; otherwise its `message`/`error` is shown as a toast.
   * Resolves true on success.
   */
  runAction(req: BlockActionRequest): Promise<boolean>
  /** Optional observer notified when a native `form` block's draft/dirty/pending state changes. */
  onFormState?(state: BlockFormState): void
  /**
   * Fetch a lazy section: POST `{_lazy: key, _params}` to the page's action
   * endpoint and return the reply's blocks. Rejects with a readable message.
   */
  loadSection?(key: string, signal: AbortSignal): Promise<BlockNode[]>
  /** Changes each time the page data is (re)loaded; open lazy sections re-fetch. */
  version?: number
}

const noPage: BlockContextValue = {
  async runAction() {
    console.warn('[aiui blocks] action ignored: the block is not rendered inside a BlockPage')
    return false
  },
}

export const BlockContext = createContext<BlockContextValue>(noPage)

export function useBlockContext(): BlockContextValue {
  return useContext(BlockContext)
}

/**
 * True inside a framed block (card, table, expander, accordion). A framed
 * block nested in another frame renders flat (no border, no extra padding):
 * the design system groups with whitespace and one hairline, never
 * card-in-card.
 */
export const InFrameContext = createContext(false)

export function useInFrame(): boolean {
  return useContext(InFrameContext)
}

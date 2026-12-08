import type { HTMLAttributes, ReactNode } from 'react'
import { useMainHasH1 } from '@/lib/useMainHasH1'

export interface FrameTitleProps extends HTMLAttributes<HTMLElement> {
  /** `chrome.mainId` of the frame's `<main>` landmark. */
  mainId: string
  children: ReactNode
}

/**
 * Shell header title that renders an `<h1>` when the routed page provides none
 * (e.g. built-in Chat, Logs, legacy views), and automatically demotes to a
 * visually identical `<span>` whenever `<main>` renders its own `<h1>` (e.g.
 * third-party plugin pages), keeping strictly one `<h1>` per screen.
 */
export function FrameTitle({ mainId, children, ...rest }: FrameTitleProps) {
  const mainHasH1 = useMainHasH1(mainId)
  if (mainHasH1) {
    return (
      <span data-aiui-frame-title="" {...rest}>
        {children}
      </span>
    )
  }
  return (
    <h1 data-aiui-frame-title="" {...rest}>
      {children}
    </h1>
  )
}

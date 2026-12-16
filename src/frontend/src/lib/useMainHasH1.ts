import { useEffect, useLayoutEffect, useState } from 'react'

const useIsomorphicLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect

/**
 * True when `root` contains a visible (non-hidden, non-`aria-hidden`) `<h1>`
 * element. Used by shell and layout frames to avoid emitting a duplicate `<h1>`
 * when the active page renders its own primary heading inside `<main>`.
 */
export function hasVisibleH1(root: ParentNode | null): boolean {
  if (!root || typeof root.querySelectorAll !== 'function') return false
  const headings = root.querySelectorAll('h1')
  for (const el of headings) {
    if (el.getAttribute('aria-hidden') === 'true') continue
    if (typeof el.closest === 'function' && el.closest('[hidden], [aria-hidden="true"]')) continue
    return true
  }
  return false
}

/**
 * Observe `<main id={mainId}>` and report whether the routed page currently
 * provides its own `<h1>`. Falls back to `false` when no `<main>` is mounted,
 * preserving the shell header's `<h1>` for built-in pages that omit one.
 */
export function useMainHasH1(mainId: string): boolean {
  const [hasH1, setHasH1] = useState(false)

  useIsomorphicLayoutEffect(() => {
    if (typeof document === 'undefined' || !mainId) {
      setHasH1(false)
      return
    }
    const main = document.getElementById(mainId)
    if (!main) {
      setHasH1(false)
      return
    }
    const sync = () => setHasH1(hasVisibleH1(main))
    sync()
    if (typeof MutationObserver === 'undefined') return
    const observer = new MutationObserver(sync)
    observer.observe(main, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['hidden', 'aria-hidden'],
    })
    return () => observer.disconnect()
  }, [mainId])

  return hasH1
}

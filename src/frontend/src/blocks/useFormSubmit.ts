/**
 * Submitting a `form` / `filter_bar` to the page action: on the submit
 * button, and on change (the whole form with `submit_on_change`, or inputs
 * marked `data-auto-submit`). Text is debounced; an automatic submit whose
 * values equal the last one posted is skipped; a change made while a submit
 * is in flight posts once more when it settles, so the page ends on the
 * latest values.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { useBlockContext, type BlockActionRequest } from './context'
import { AUTO_SUBMIT_EVENTS, DEBOUNCE_MS, autoSubmitKind, collectFormValues } from './formState'

type Patch = Record<string, unknown>

export interface FormSubmitter {
  formRef: RefObject<HTMLFormElement | null>
  busy: boolean
  pendingAction: string | null
  /** Post the form's values, with `patch` on top. `auto` skips a repeat of the last post. */
  submit(patch?: Patch, auto?: boolean, actionId?: string, actionLabel?: string): Promise<boolean>
}

/** `opts`: a `form`'s `method` / `update_url` (see BlockActionRequest). */
export function useFormSubmit(
  label: string,
  submitOnChange: boolean,
  opts: Pick<BlockActionRequest, 'method' | 'updateUrl'> = {},
): FormSubmitter {
  const { method, updateUrl } = opts
  const ctx = useBlockContext()
  const formRef = useRef<HTMLFormElement | null>(null)
  const [busy, setBusy] = useState(false)
  const [pendingAction, setPendingAction] = useState<string | null>(null)
  const st = useRef<{ last: string; running: boolean; queued: Patch | null; timer?: ReturnType<typeof setTimeout> }>({
    last: '',
    running: false,
    queued: null,
  })

  const submit = useCallback(
    async (patch?: Patch, auto = false, actionId?: string, actionLabel?: string): Promise<boolean> => {
      const s = st.current
      clearTimeout(s.timer)
      const form = formRef.current
      if (!form) return false
      if (s.running) {
        s.queued = { ...s.queued, ...patch }
        return false
      }
      const body = { ...collectFormValues(form), ...patch }
      const key = JSON.stringify(body)
      if (auto && key === s.last) return true
      s.last = key
      s.running = true
      setBusy(true)
      setPendingAction(actionId ?? (typeof body.action === 'string' && body.action ? body.action : 'submit'))
      let ok = false
      try {
        ok = await ctx.runAction({ body, label: actionLabel ?? label, method, updateUrl })
      } finally {
        s.running = false
        setBusy(false)
        setPendingAction(null)
        const next = s.queued
        s.queued = null
        if (next) void submit(next, true)
      }
      return ok
    },
    [ctx, label, method, updateUrl],
  )

  useEffect(() => {
    const form = formRef.current
    if (!form) return
    const s = st.current
    const onEvent = (e: Event) => {
      const kind = autoSubmitKind(e, submitOnChange)
      if (!kind) return
      clearTimeout(s.timer)
      if (kind === 'debounce') s.timer = setTimeout(() => void submit(undefined, true), DEBOUNCE_MS)
      else void submit(undefined, true)
    }
    for (const t of AUTO_SUBMIT_EVENTS) form.addEventListener(t, onEvent)
    return () => {
      clearTimeout(s.timer)
      for (const t of AUTO_SUBMIT_EVENTS) form.removeEventListener(t, onEvent)
    }
  }, [submit, submitOnChange])

  return { formRef, busy, pendingAction, submit }
}

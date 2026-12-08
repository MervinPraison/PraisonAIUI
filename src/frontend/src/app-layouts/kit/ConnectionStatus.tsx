import { cn } from '@/lib/utils'
import { useConnectionState } from './useOnline'

/** Quiet live status dot ("Connected" / "Disconnected" / "Offline") for the foot of a sidebar. */
export function ConnectionStatus({ detail, className }: { detail?: string; className?: string }) {
  const state = useConnectionState()
  const label =
    state === 'online'
      ? detail
        ? `Connected · ${detail}`
        : 'Connected'
      : state === 'disconnected'
        ? 'Disconnected'
        : 'Offline'
  return (
    <span
      role="status"
      data-aiui-connection={state}
      className={cn('inline-flex items-center gap-1.5 text-xs text-muted-foreground', className)}
    >
      <span aria-hidden="true" className={cn('size-1.5 shrink-0 rounded-full', state === 'online' ? 'bg-success' : 'bg-destructive')} />
      {label}
    </span>
  )
}

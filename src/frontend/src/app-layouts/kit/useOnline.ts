import { useSyncExternalStore } from 'react'
import { getConnectionState, subscribeConnection, type ConnectionState } from '@/sdk/connection'

/**
 * Live app-server connectivity (`'online' | 'disconnected' | 'offline'`).
 * Combines browser online/offline state with same-origin fetch/SSE transport
 * signals so a stopped local server flips out of `'online'` immediately and
 * recovers automatically once it comes back.
 */
export function useConnectionState(): ConnectionState {
  return useSyncExternalStore(subscribeConnection, getConnectionState, getConnectionState)
}

/** True when both the browser and the app server are reachable. */
export function useOnline(): boolean {
  return useConnectionState() === 'online'
}

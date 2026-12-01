/**
 * Voice input for the composer (the realtime feature, `features/realtime.py`):
 * whether this app turned it on. Only this probe is in the chat route; the
 * recorder (./VoiceInput, with ./voiceRecorder) is a lazy chunk the composer fetches
 * only once `GET /api/realtime/voice` says `enabled`; an app without a
 * realtime manager that transcribes, or with the feature off (404), never
 * downloads it.
 */
import { useEffect, useState } from 'react'

export const VOICE_URL = '/api/realtime/voice'

export interface VoiceConfig {
  enabled: boolean
  /** The recorder stops by itself after this many seconds. */
  maxSeconds: number
  /** The server refuses a larger clip. */
  maxBytes: number
  /** Full-duplex live voice conversation is enabled by the app's realtime manager. */
  liveEnabled?: boolean
  provider?: string
  transport?: 'webrtc' | 'websocket'
  model?: string
  voice?: string
  inputSampleRate?: number
  outputSampleRate?: number
}

const num = (v: unknown, fallback: number) => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : fallback)
const str = (v: unknown) => (typeof v === 'string' && v.trim() ? v.trim() : undefined)

/** The server's answer as a VoiceConfig (anything unexpected is "off"). */
export function parseVoiceConfig(data: unknown): VoiceConfig | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  const enabled = d.enabled === true
  const liveEnabled = d.live_enabled === true
  if (!enabled && !liveEnabled) return null
  const base: VoiceConfig = {
    enabled,
    maxSeconds: num(d.max_seconds, 120),
    maxBytes: num(d.max_bytes, 8 * 1024 * 1024),
  }
  if (!liveEnabled) return base
  return {
    ...base,
    liveEnabled: true,
    provider: str(d.provider),
    transport: d.transport === 'webrtc' ? 'webrtc' : 'websocket',
    model: str(d.model),
    voice: str(d.voice),
    inputSampleRate: typeof d.input_sample_rate === 'number' ? d.input_sample_rate : undefined,
    outputSampleRate: typeof d.output_sample_rate === 'number' ? d.output_sample_rate : undefined,
  }
}

let probe: Promise<VoiceConfig | null> | null = null

/** One request per page view: the app's voice input setting (null: off). */
export function loadVoiceConfig(fetchImpl: typeof fetch = fetch): Promise<VoiceConfig | null> {
  probe ??= fetchImpl(VOICE_URL, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((r) => (r.ok ? r.json() : null))
    .then(parseVoiceConfig)
    .catch(() => null)
  return probe
}

export function resetVoiceConfigForTests(): void {
  probe = null
}

/** The voice input setting once known; null while loading and when off. */
export function useVoiceConfig(): VoiceConfig | null {
  const [config, setConfig] = useState<VoiceConfig | null>(null)
  useEffect(() => {
    let live = true
    void loadVoiceConfig().then((c) => {
      if (live) setConfig(c)
    })
    return () => {
      live = false
    }
  }, [])
  return config
}

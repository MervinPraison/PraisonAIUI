/**
 * Full-duplex Live Voice Conversation control for the chat composer.
 * Loaded only inside the lazy VoiceInput chunk — 0 B on shell boot or /chat.
 * Uses semantic design tokens only (DESIGN.md R14): light/dark + 390 px safe.
 */
import { useCallback, useEffect, useRef, useState, type JSX } from 'react'
import { AudioLines, Hand, Mic, MicOff, PhoneOff, Send } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { notify } from '@/sdk/notify'
import { cn } from '@/lib/utils'
import { micErrorMessage } from './voiceRecorder'
import {
  startLiveVoiceSession,
  type LivePhase,
  type LiveSessionHandle,
  type LiveTranscriptLine,
} from './liveAudio'

export interface LiveVoiceProps {
  provider?: string
  transport?: 'webrtc' | 'websocket'
  model?: string
  voice?: string
  inputSampleRate?: number
  outputSampleRate?: number
}

const DEFAULT_BARS = [0.2, 0.35, 0.5, 0.35, 0.2]

export default function LiveVoice({
  provider,
  transport = 'websocket',
  model,
  voice,
  inputSampleRate,
  outputSampleRate,
}: LiveVoiceProps): JSX.Element {
  const [phase, setPhase] = useState<LivePhase>('idle')
  const [muted, setMuted] = useState(false)
  const [bars, setBars] = useState<number[]>(DEFAULT_BARS)
  const [lastLine, setLastLine] = useState<LiveTranscriptLine | null>(null)
  const handleRef = useRef<LiveSessionHandle | null>(null)
  // Bumped by endCall so a session that finishes connecting after End/unmount is stopped, not kept live.
  const attempt = useRef(0)

  const endCall = useCallback(async () => {
    attempt.current += 1
    const h = handleRef.current
    handleRef.current = null
    setMuted(false)
    if (h) await h.stop()
    setPhase('idle')
  }, [])

  useEffect(() => () => void endCall(), [endCall])

  useEffect(() => {
    if (phase === 'idle') return
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      void endCall()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [phase, endCall])

  const startCall = async () => {
    if (handleRef.current || phase !== 'idle') return
    setLastLine(null)
    const mine = ++attempt.current
    try {
      const handle = await startLiveVoiceSession({
        transport,
        provider,
        model,
        voice,
        inputSampleRate,
        outputSampleRate,
        onPhase: setPhase,
        onLevel: setBars,
        onTranscript: setLastLine,
        onError: (msg) => void notify(msg, { type: 'error', duration: 8000 }),
        onEnded: () => {
          handleRef.current = null
          setMuted(false)
          setBars(DEFAULT_BARS)
        },
      })
      if (mine !== attempt.current) {
        await handle.stop()
        return
      }
      handleRef.current = handle
    } catch (err) {
      if (mine !== attempt.current) return
      const msg = err instanceof DOMException ? micErrorMessage(err) : err instanceof Error ? err.message : 'Could not start live voice.'
      void notify(msg, { type: 'error', duration: 8000 })
      setPhase('idle')
    }
  }

  const toggleMute = () => {
    const next = !muted
    setMuted(next)
    handleRef.current?.setMuted(next)
  }

  const active = phase !== 'idle'
  const statusText =
    phase === 'connecting'
      ? 'Connecting live voice'
      : muted
        ? 'Live voice muted'
        : phase === 'speaking'
          ? 'Assistant speaking'
          : phase === 'listening'
            ? 'Listening'
            : ''

  if (!active) {
    return (
      <span className="flex shrink-0 items-center" data-live-voice="idle">
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          className="shrink-0 rounded-lg text-muted-foreground hover:text-foreground"
          aria-label="Start live voice conversation"
          aria-pressed="false"
          title={provider ? `Live voice (${provider})` : 'Live voice conversation'}
          onClick={() => void startCall()}
        >
          <AudioLines />
        </Button>
        <span className="sr-only" role="status" aria-live="polite" />
      </span>
    )
  }

  return (
    <span
      className="flex min-w-0 shrink-0 items-center gap-1 rounded-lg border border-border bg-muted/60 px-1.5 py-0.5 text-xs text-foreground"
      data-live-voice={phase}
      data-live-provider={provider ?? 'default'}
    >
      {phase === 'connecting' ? (
        <Spinner size="sm" />
      ) : (
        <span className="flex h-4 items-center gap-0.5 px-0.5" aria-hidden="true">
          {bars.map((lvl, idx) => (
            <span
              key={idx}
              className={cn(
                'w-0.5 rounded-full motion-safe:transition-[height] motion-safe:duration-75',
                phase === 'speaking' ? 'bg-primary' : muted ? 'bg-muted-foreground/40' : 'bg-foreground/75',
              )}
              style={{ height: `${Math.round(Math.max(20, Math.min(100, lvl * 100)))}%` }}
            />
          ))}
        </span>
      )}

      <span className="hidden max-w-28 truncate text-muted-foreground sm:inline" title={lastLine?.text || statusText}>
        {lastLine?.text ? lastLine.text : muted ? 'Muted' : phase === 'speaking' ? 'Speaking' : phase === 'connecting' ? 'Connecting' : 'Listening'}
      </span>

      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        className="size-6 rounded-md text-muted-foreground hover:text-foreground"
        aria-label={muted ? 'Unmute microphone' : 'Mute microphone'}
        aria-pressed={muted}
        title={muted ? 'Unmute' : 'Mute'}
        onClick={toggleMute}
      >
        {muted ? <MicOff className="size-3.5" /> : <Mic className="size-3.5" />}
      </Button>

      {phase === 'speaking' ? (
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          className="size-6 rounded-md text-muted-foreground hover:text-foreground"
          aria-label="Interrupt assistant"
          title="Interrupt"
          onClick={() => handleRef.current?.interrupt()}
        >
          <Hand className="size-3.5" />
        </Button>
      ) : transport === 'websocket' && phase === 'listening' ? (
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          className="size-6 rounded-md text-muted-foreground hover:text-foreground"
          aria-label="Send spoken turn"
          title="Send turn"
          onClick={() => handleRef.current?.commitTurn()}
        >
          <Send className="size-3.5" />
        </Button>
      ) : null}

      <Button
        type="button"
        variant="destructive"
        size="icon-xs"
        className="size-6 rounded-md"
        aria-label="End live voice conversation"
        title="End live voice (Esc)"
        onClick={() => void endCall()}
      >
        <PhoneOff className="size-3.5" />
      </Button>

      <span className="sr-only" role="status" aria-live="polite">
        {statusText}
      </span>
    </span>
  )
}

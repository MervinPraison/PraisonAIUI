/**
 * Full-duplex audio engine for LiveVoice (lazy chunk, never on boot or /chat).
 *
 * Supports two transports behind one clean interface:
 *  - WebRTC (`POST /api/realtime/sdp` + `oai-events` data channel) for OpenAI & Azure
 *  - Bidirectional PCM16 WebSocket (`POST /api/realtime/session` +
 *    `openWebSocket('/ws/realtime/<id>')`) for Gemini Live, xAI Grok, ElevenLabs,
 *    Deepgram, Groq, AssemblyAI, Cartesia, and custom PraisonAI pipelines.
 */
import { openWebSocket } from '@/sdk/realtime'

export type LivePhase = 'idle' | 'connecting' | 'listening' | 'speaking'

export interface LiveTranscriptLine {
  role: 'user' | 'assistant'
  text: string
  final: boolean
}

export interface LiveSessionOptions {
  transport: 'webrtc' | 'websocket'
  provider?: string
  model?: string
  voice?: string
  inputSampleRate?: number
  outputSampleRate?: number
  onPhase: (phase: LivePhase) => void
  onLevel: (levels: number[]) => void
  onTranscript: (line: LiveTranscriptLine) => void
  onError: (message: string) => void
  onEnded: () => void
}

export interface LiveSessionHandle {
  setMuted: (muted: boolean) => void
  interrupt: () => void
  commitTurn: () => void
  stop: () => Promise<void>
}

export const REALTIME_SDP_URL = '/api/realtime/sdp'
export const REALTIME_SESSION_URL = '/api/realtime/session'

/** Downsample Float32 [-1, 1] audio to signed 16-bit little-endian PCM bytes. */
export function downsampleToPcm16(input: Float32Array, fromRate: number, toRate: number): ArrayBuffer {
  if (fromRate <= 0 || toRate <= 0 || input.length === 0) return new ArrayBuffer(0)
  const ratio = fromRate / toRate
  const outLen = Math.max(1, Math.floor(input.length / ratio))
  const out = new Int16Array(outLen)
  for (let i = 0; i < outLen; i++) {
    const start = Math.floor(i * ratio)
    const end = Math.min(input.length, Math.max(start + 1, Math.floor((i + 1) * ratio)))
    let sum = 0
    for (let j = start; j < end; j++) sum += input[j]
    const sample = Math.max(-1, Math.min(1, sum / (end - start)))
    out[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff
  }
  return out.buffer
}

/** Decode base64 signed 16-bit little-endian PCM into Float32 [-1, 1]. */
export function pcm16Base64ToFloat32(b64: string): Float32Array {
  const bin = atob(b64)
  const len = Math.floor(bin.length / 2)
  const out = new Float32Array(len)
  for (let i = 0; i < len; i++) {
    const lo = bin.charCodeAt(i * 2)
    const hi = bin.charCodeAt(i * 2 + 1)
    let val = (hi << 8) | lo
    if (val >= 0x8000) val -= 0x10000
    out[i] = val / 0x8000
  }
  return out
}

/** Sample 5 normalized [0, 1] frequency bars from an AnalyserNode. */
export function sampleBars(analyser: AnalyserNode | null, count = 5): number[] {
  if (!analyser) return Array.from({ length: count }, () => 0.15)
  const bins = new Uint8Array(analyser.frequencyBinCount)
  analyser.getByteFrequencyData(bins)
  const step = Math.max(1, Math.floor(bins.length / (count * 2)))
  const bars: number[] = []
  for (let i = 0; i < count; i++) {
    const v = (bins[i * step] ?? 0) / 255
    bars.push(Math.max(0.15, Math.min(1, v)))
  }
  return bars
}

/** Gapless PCM16 player with instant barge-in interrupt. */
class PcmStreamPlayer {
  private ctx: AudioContext
  private analyser: AnalyserNode
  private nextTime = 0
  private active = new Set<AudioBufferSourceNode>()
  private onIdle: () => void

  constructor(onIdle: () => void) {
    this.ctx = new AudioContext()
    this.analyser = this.ctx.createAnalyser()
    this.analyser.fftSize = 256
    this.analyser.connect(this.ctx.destination)
    this.onIdle = onIdle
  }

  getAnalyser(): AnalyserNode {
    return this.analyser
  }

  enqueue(b64: string, sampleRate: number): void {
    const samples = pcm16Base64ToFloat32(b64)
    if (!samples.length) return
    if (this.ctx.state === 'suspended') void this.ctx.resume()
    const buf = this.ctx.createBuffer(1, samples.length, sampleRate || 24000)
    buf.getChannelData(0).set(samples)
    const src = this.ctx.createBufferSource()
    src.buffer = buf
    src.connect(this.analyser)
    const now = this.ctx.currentTime
    const startAt = Math.max(now, this.nextTime)
    this.nextTime = startAt + buf.duration
    this.active.add(src)
    src.onended = () => {
      this.active.delete(src)
      if (this.active.size === 0) this.onIdle()
    }
    src.start(startAt)
  }

  interrupt(): void {
    for (const src of this.active) {
      try {
        src.stop()
      } catch {
        // already stopped
      }
    }
    this.active.clear()
    this.nextTime = 0
    this.onIdle()
  }

  async close(): Promise<void> {
    this.interrupt()
    await this.ctx.close().catch(() => undefined)
  }
}

async function startWebRtcSession(opts: LiveSessionOptions, stream: MediaStream): Promise<LiveSessionHandle> {
  const pc = new RTCPeerConnection()
  for (const track of stream.getTracks()) pc.addTrack(track, stream)

  const remoteAudio = document.createElement('audio')
  remoteAudio.autoplay = true
  const audioCtx = new AudioContext()
  const micAnalyser = audioCtx.createAnalyser()
  micAnalyser.fftSize = 256
  audioCtx.createMediaStreamSource(stream).connect(micAnalyser)
  let remoteAnalyser: AnalyserNode | null = null
  let speaking = false

  pc.ontrack = (e) => {
    const remoteStream = e.streams[0]
    remoteAudio.srcObject = remoteStream
    try {
      remoteAnalyser = audioCtx.createAnalyser()
      remoteAnalyser.fftSize = 256
      audioCtx.createMediaStreamSource(remoteStream).connect(remoteAnalyser)
    } catch {
      remoteAnalyser = null
    }
  }

  const dc = pc.createDataChannel('oai-events')
  let assistantBuf = ''
  dc.onmessage = (e) => {
    try {
      const ev = JSON.parse(String(e.data)) as Record<string, unknown>
      const t = String(ev.type ?? '')
      if (t === 'response.audio_transcript.delta' || t === 'response.output_audio_transcript.delta') {
        speaking = true
        opts.onPhase('speaking')
        assistantBuf += String(ev.delta ?? '')
        opts.onTranscript({ role: 'assistant', text: assistantBuf, final: false })
      } else if (t === 'response.audio_transcript.done' || t === 'response.output_audio_transcript.done') {
        const text = String(ev.transcript ?? assistantBuf).trim()
        assistantBuf = ''
        if (text) opts.onTranscript({ role: 'assistant', text, final: true })
      } else if (t === 'response.done') {
        speaking = false
        opts.onPhase('listening')
      } else if (t === 'conversation.item.input_audio_transcription.completed') {
        const text = String(ev.transcript ?? '').trim()
        if (text) opts.onTranscript({ role: 'user', text, final: true })
      } else if (t === 'input_audio_buffer.speech_started') {
        speaking = false
        opts.onPhase('listening')
      }
    } catch {
      // ignore non-JSON data-channel frames
    }
  }

  try {
    const offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    const qs = new URLSearchParams()
    if (opts.model) qs.set('model', opts.model)
    if (opts.voice) qs.set('voice', opts.voice)
    const query = qs.toString()
    const res = await fetch(query ? `${REALTIME_SDP_URL}?${query}` : REALTIME_SDP_URL, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/sdp' },
      body: offer.sdp ?? '',
    })
    if (!res.ok) throw new Error(`Could not start live WebRTC session (HTTP ${res.status}).`)
    await pc.setRemoteDescription({ type: 'answer', sdp: await res.text() })
  } catch (err) {
    pc.close()
    await audioCtx.close().catch(() => undefined)
    throw err
  }
  opts.onPhase('listening')

  let stopped = false
  let raf = 0
  const tick = () => {
    if (stopped) return
    opts.onLevel(sampleBars(speaking && remoteAnalyser ? remoteAnalyser : micAnalyser))
    raf = window.requestAnimationFrame(tick)
  }
  raf = window.requestAnimationFrame(tick)

  const stop = async () => {
    if (stopped) return
    stopped = true
    window.cancelAnimationFrame(raf)
    try {
      dc.close()
    } catch {
      // ignore
    }
    pc.close()
    remoteAudio.srcObject = null
    for (const track of stream.getTracks()) track.stop()
    await audioCtx.close().catch(() => undefined)
    opts.onPhase('idle')
    opts.onEnded()
  }

  pc.onconnectionstatechange = () => {
    if (pc.connectionState === 'failed' || pc.connectionState === 'closed') void stop()
  }

  return {
    setMuted: (muted) => {
      for (const track of stream.getAudioTracks()) track.enabled = !muted
    },
    interrupt: () => {
      if (dc.readyState === 'open') dc.send(JSON.stringify({ type: 'response.cancel' }))
      speaking = false
      opts.onPhase('listening')
    },
    commitTurn: () => {
      if (dc.readyState === 'open') dc.send(JSON.stringify({ type: 'input_audio_buffer.commit' }))
    },
    stop,
  }
}

async function startWebSocketSession(opts: LiveSessionOptions, stream: MediaStream): Promise<LiveSessionHandle> {
  const createRes = await fetch(REALTIME_SESSION_URL, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ model: opts.model, voice: opts.voice }),
  })
  const session = (await createRes.json().catch(() => ({}))) as {
    session_id?: string
    type?: string
    error?: string
    input_sample_rate?: number
    output_sample_rate?: number
  }
  if (!createRes.ok || session.type === 'error' || !session.session_id) {
    throw new Error(session.error || `Could not create live voice session (HTTP ${createRes.status}).`)
  }

  const sessionId = session.session_id
  const inRate = session.input_sample_rate || opts.inputSampleRate || 16000
  const outRate = session.output_sample_rate || opts.outputSampleRate || 24000
  const closeSession = () =>
    fetch(`${REALTIME_SESSION_URL}/${encodeURIComponent(sessionId)}`, {
      method: 'DELETE',
      credentials: 'same-origin',
    }).catch(() => undefined)
  let ws: WebSocket
  try {
    ws = await openWebSocket(`/ws/realtime/${encodeURIComponent(sessionId)}`)
  } catch (err) {
    await closeSession()
    throw err
  }

  let muted = false
  let stopped = false
  let speaking = false

  const player = new PcmStreamPlayer(() => {
    speaking = false
    if (!stopped) opts.onPhase('listening')
  })

  const micCtx = new AudioContext()
  const micSrc = micCtx.createMediaStreamSource(stream)
  const micAnalyser = micCtx.createAnalyser()
  micAnalyser.fftSize = 256
  const processor = micCtx.createScriptProcessor(4096, 1, 1)
  micSrc.connect(micAnalyser)
  micAnalyser.connect(processor)
  processor.connect(micCtx.destination)

  processor.onaudioprocess = (ev) => {
    if (stopped || muted || ws.readyState !== WebSocket.OPEN) return
    const pcm = downsampleToPcm16(ev.inputBuffer.getChannelData(0), micCtx.sampleRate, inRate)
    if (pcm.byteLength > 0) ws.send(pcm)
  }

  let assistantBuf = ''
  ws.onmessage = (e) => {
    try {
      const ev = JSON.parse(String(e.data)) as Record<string, unknown>
      const t = String(ev.type ?? '')
      if (t === 'session.ready') {
        opts.onPhase('listening')
      } else if (t === 'audio_chunk' && typeof ev.data === 'string') {
        speaking = true
        opts.onPhase('speaking')
        player.enqueue(ev.data, typeof ev.sample_rate === 'number' ? ev.sample_rate : outRate)
      } else if (t === 'audio_interrupt') {
        player.interrupt()
      } else if (t === 'transcript' && typeof ev.text === 'string') {
        const role = ev.role === 'user' ? 'user' : 'assistant'
        const isFinal = Boolean(ev.final)
        if (role === 'assistant') {
          assistantBuf = isFinal ? ev.text : assistantBuf + ev.text
          opts.onTranscript({ role, text: assistantBuf, final: isFinal })
          if (isFinal) assistantBuf = ''
        } else {
          opts.onTranscript({ role, text: ev.text, final: isFinal })
        }
      } else if (t === 'turn_complete') {
        assistantBuf = ''
      } else if (t === 'error' && typeof ev.error === 'string') {
        opts.onError(ev.error)
      }
    } catch {
      // ignore malformed frames
    }
  }

  let raf = 0
  const tick = () => {
    if (stopped) return
    opts.onLevel(sampleBars(speaking ? player.getAnalyser() : micAnalyser))
    raf = window.requestAnimationFrame(tick)
  }
  raf = window.requestAnimationFrame(tick)

  const stop = async () => {
    if (stopped) return
    stopped = true
    window.cancelAnimationFrame(raf)
    processor.disconnect()
    micAnalyser.disconnect()
    micSrc.disconnect()
    for (const track of stream.getTracks()) track.stop()
    if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) ws.close()
    await micCtx.close().catch(() => undefined)
    await player.close()
    await closeSession()
    opts.onPhase('idle')
    opts.onEnded()
  }

  ws.onclose = () => {
    if (!stopped) void stop()
  }
  ws.onerror = () => {
    if (!stopped) opts.onError('Live voice connection interrupted.')
  }

  return {
    setMuted: (m) => {
      muted = m
      for (const track of stream.getAudioTracks()) track.enabled = !m
    },
    interrupt: () => {
      player.interrupt()
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'interrupt' }))
    },
    commitTurn: () => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'audio_commit' }))
    },
    stop,
  }
}

export async function startLiveVoiceSession(opts: LiveSessionOptions): Promise<LiveSessionHandle> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error('Live voice requires microphone access in this browser.')
  }
  opts.onPhase('connecting')
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  })
  try {
    return opts.transport === 'webrtc'
      ? await startWebRtcSession(opts, stream)
      : await startWebSocketSession(opts, stream)
  } catch (err) {
    for (const track of stream.getTracks()) track.stop()
    opts.onPhase('idle')
    throw err
  }
}

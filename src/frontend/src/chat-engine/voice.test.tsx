// Voice input in the composer: when it shows, how it records, what it says on failure.
import { afterEach, test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import VoiceInput from './VoiceInput'
import LiveVoice from './LiveVoice'
import { downsampleToPcm16, pcm16Base64ToFloat32, sampleBars, startLiveVoiceSession } from './liveAudio'
import { loadVoiceConfig, parseVoiceConfig, resetVoiceConfigForTests, VOICE_URL } from './voice'
import { clock, MIC_BLOCKED, micErrorMessage, pickRecordingType, withTranscript } from './voiceRecorder'

afterEach(() => resetVoiceConfigForTests())

test('parseVoiceConfig: on only when the server says enabled: true', () => {
  assert.deepEqual(parseVoiceConfig({ enabled: true, max_seconds: 60, max_bytes: 1000 }), { enabled: true, maxSeconds: 60, maxBytes: 1000 })
  assert.deepEqual(parseVoiceConfig({ enabled: true }), { enabled: true, maxSeconds: 120, maxBytes: 8 * 1024 * 1024 })
  assert.equal(parseVoiceConfig({ enabled: false, max_seconds: 60 }), null)
  assert.equal(parseVoiceConfig({ enabled: 'yes' }), null)
  assert.equal(parseVoiceConfig(null), null)
})

test('loadVoiceConfig: one request per page view; the feature off (404) or a network error is "off"', async () => {
  const calls: string[] = []
  const ok = (async (url: string) => {
    calls.push(url)
    return new Response(JSON.stringify({ enabled: true, max_seconds: 30 }), { status: 200 })
  }) as unknown as typeof fetch
  assert.equal((await loadVoiceConfig(ok))?.maxSeconds, 30)
  await loadVoiceConfig(ok)
  assert.deepEqual(calls, [VOICE_URL])

  resetVoiceConfigForTests()
  assert.equal(await loadVoiceConfig((async () => new Response('', { status: 404 })) as unknown as typeof fetch), null)
  resetVoiceConfigForTests()
  assert.equal(await loadVoiceConfig((async () => { throw new TypeError('offline') }) as unknown as typeof fetch), null)
})

test('pickRecordingType: Opus in WebM first, MP4 for Safari, else let the browser choose', () => {
  assert.equal(pickRecordingType(() => true), 'audio/webm;codecs=opus')
  assert.equal(pickRecordingType((t) => t === 'audio/mp4'), 'audio/mp4')
  assert.equal(pickRecordingType(() => false), '')
  assert.equal(pickRecordingType(() => { throw new Error('no') }), '')
})

test('micErrorMessage: a blocked permission says how to allow it', () => {
  assert.equal(micErrorMessage(new DOMException('denied', 'NotAllowedError')), MIC_BLOCKED)
  assert.equal(micErrorMessage({ name: 'SecurityError' }), MIC_BLOCKED)
  assert.match(micErrorMessage({ name: 'NotFoundError' }), /No microphone was found/)
  assert.match(micErrorMessage({ name: 'NotReadableError' }), /busy in another app/)
  assert.match(micErrorMessage(new Error('?')), /could not start/)
})

test('withTranscript: the text goes after what is typed, trimmed; nothing heard changes nothing', () => {
  assert.equal(withTranscript('', ' hello '), 'hello')
  assert.equal(withTranscript('Summarise this:  ', 'the plan'), 'Summarise this: the plan')
  assert.equal(withTranscript('draft', '   '), 'draft')
  assert.equal(clock(0), '0:00')
  assert.equal(clock(65.9), '1:05')
})

test('the button at rest: a named, unpressed toggle with a polite status region', () => {
  const html = renderToStaticMarkup(createElement(VoiceInput, { maxSeconds: 60, maxBytes: 1000 }))
  assert.match(html, /data-voice-input="idle"/)
  assert.match(html, /<button[^>]*aria-label="Record a voice message"/)
  assert.match(html, /aria-pressed="false"/)
  assert.match(html, /role="status" aria-live="polite"/)
  assert.match(html, /lucide-mic/)
})

test('parseVoiceConfig: parses live_enabled provider metadata cleanly (even if dictation is off)', () => {
  const cfg = parseVoiceConfig({
    enabled: false,
    live_enabled: true,
    provider: 'gemini',
    transport: 'websocket',
    model: 'gemini-2.5-flash-native-audio-latest',
    voice: 'Puck',
    input_sample_rate: 16000,
    output_sample_rate: 24000,
  })
  assert.deepEqual(cfg, {
    enabled: false,
    maxSeconds: 120,
    maxBytes: 8 * 1024 * 1024,
    liveEnabled: true,
    provider: 'gemini',
    transport: 'websocket',
    model: 'gemini-2.5-flash-native-audio-latest',
    voice: 'Puck',
    inputSampleRate: 16000,
    outputSampleRate: 24000,
  })
})

test('liveAudio PCM16 roundtrip and bar sampler', () => {
  const input = new Float32Array([0, 0.5, -0.5, 1, -1, 0.25])
  const buf = downsampleToPcm16(input, 48000, 16000)
  assert.equal(buf.byteLength, 4) // 2 samples * 2 bytes
  const bytes = new Uint8Array(buf)
  let bin = ''
  for (const b of bytes) bin += String.fromCharCode(b)
  const decoded = pcm16Base64ToFloat32(btoa(bin))
  assert.equal(decoded.length, 2)
  assert.ok(Math.abs(decoded[0] - 0) < 0.01)
  assert.ok(Math.abs(decoded[1] - 0.083) < 0.02)
  assert.equal(sampleBars(null, 5).length, 5)
})

test('LiveVoice & VoiceInput dual controls render accessible buttons with liveEnabled', () => {
  const liveOnly = renderToStaticMarkup(createElement(LiveVoice, { provider: 'openai', transport: 'webrtc' }))
  assert.match(liveOnly, /data-live-voice="idle"/)
  assert.match(liveOnly, /aria-label="Start live voice conversation"/)

  const both = renderToStaticMarkup(
    createElement(VoiceInput, { enabled: true, liveEnabled: true, provider: 'gemini', transport: 'websocket', maxSeconds: 60, maxBytes: 1000 }),
  )
  assert.match(both, /aria-label="Record a voice message"/)
  assert.match(both, /aria-label="Start live voice conversation"/)
})

test('liveAudio WebRTC: a failed SDP exchange releases the peer connection, audio context and mic', async () => {
  const g = globalThis as Record<string, unknown>
  const saved = { fetch: g.fetch, RTCPeerConnection: g.RTCPeerConnection, AudioContext: g.AudioContext, document: g.document }
  const savedNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  const closed: string[] = []
  const node = { connect: () => undefined, fftSize: 0 }
  g.document = { createElement: () => ({}) }
  g.AudioContext = class {
    createAnalyser = () => node
    createMediaStreamSource = () => node
    close = async () => void closed.push('ctx')
  }
  g.RTCPeerConnection = class {
    addTrack() {}
    createDataChannel = () => ({})
    createOffer = async () => ({ type: 'offer', sdp: 'v=0' })
    async setLocalDescription() {}
    close = () => void closed.push('pc')
  }
  g.fetch = async () => {
    throw new TypeError('network down')
  }
  const track = { stop: () => void closed.push('track') }
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [track] }) } },
  })
  try {
    const phases: string[] = []
    await assert.rejects(
      startLiveVoiceSession({
        transport: 'webrtc',
        onPhase: (p) => void phases.push(p),
        onLevel: () => undefined,
        onTranscript: () => undefined,
        onError: () => undefined,
        onEnded: () => undefined,
      }),
      /network down/,
    )
    assert.deepEqual(closed.sort(), ['ctx', 'pc', 'track'])
    assert.deepEqual(phases, ['connecting', 'idle'])
  } finally {
    Object.assign(g, saved)
    if (savedNav) Object.defineProperty(globalThis, 'navigator', savedNav)
  }
})

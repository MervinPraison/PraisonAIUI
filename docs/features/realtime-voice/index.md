# Realtime Voice

> Full-duplex speech-to-speech conversations and voice input across 10 built-in providers in PraisonAIUI.

Talk directly to your AI agent in real time with **full-duplex speech-to-speech conversations**, live animated audio visualization, instant **barge-in interruption**, and optional **push-to-talk dictation** — all built into the PraisonAIUI chat composer with zero boilerplate.

Unlike frameworks that expose only raw microphone chunk hooks and leave you to hand-write WebRTC signaling, WebSocket bridges, audio queues, and tool-calling loops, PraisonAIUI ships **10 ready-to-use realtime voice providers** plus an extensible `RealtimeProtocol` registry.

## Provider Comparison

| Provider | ID | Transport | Live Speech-to-Speech | Dictation (STT) | Best For | Guide |
|---|---|---|---|---|---|---|
| **OpenAI Realtime** | `openai` | WebRTC + WS | Yes | Yes | Lowest-latency native speech-to-speech (`gpt-realtime-mini`) | [OpenAI](https://ui.praison.ai/docs/features/realtime-voice/openai.md) |
| **Google Gemini Live** | `gemini` | WebSocket PCM16 | Yes | Yes | Multimodal Live API native audio (`gemini-2.5-flash-native-audio-latest`) | [Gemini Live](https://ui.praison.ai/docs/features/realtime-voice/gemini.md) |
| **xAI Grok Voice** | `xai` | WebSocket PCM16 | Yes | — | Expressive Grok voices (`Ara`, `Rex`, `Sal`, `Eve`, `Leo`) | [xAI Grok](https://ui.praison.ai/docs/features/realtime-voice/xai.md) |
| **Azure OpenAI Realtime** | `azure` | WebRTC + WS | Yes | Yes | Enterprise compliance & private Azure deployments | [Azure OpenAI](https://ui.praison.ai/docs/features/realtime-voice/azure.md) |
| **ElevenLabs ConvAI** | `elevenlabs` | WebSocket PCM16 | Yes | Yes (Scribe) | Ultra-realistic cloned & studio voices | [ElevenLabs](https://ui.praison.ai/docs/features/realtime-voice/elevenlabs.md) |
| **Deepgram Voice Agent** | `deepgram` | WebSocket PCM16 | Yes | Yes (Nova-3) | Nova-3 STT + any LLM + Aura-2 TTS over one socket | [Deepgram](https://ui.praison.ai/docs/features/realtime-voice/deepgram.md) |
| **Groq Voice** | `groq` | WebSocket PCM16 | Yes | Yes | Sub-300 ms Whisper Turbo + Agent + Orpheus TTS | [Groq](https://ui.praison.ai/docs/features/realtime-voice/groq.md) |
| **AssemblyAI Voice** | `assemblyai` | WebSocket PCM16 | Yes | Yes | High-accuracy Universal STT + PraisonAI Agent | [AssemblyAI](https://ui.praison.ai/docs/features/realtime-voice/assemblyai.md) |
| **Cartesia Sonic-2** | `cartesia` | WebSocket PCM16 | Yes | Pluggable | Ultra-low-latency Sonic-2 TTS + PraisonAI Agent | [Cartesia](https://ui.praison.ai/docs/features/realtime-voice/cartesia.md) |
| **Custom Pipeline** | `pipeline` | WebSocket PCM16 | Yes | Pluggable | Any STT + any PraisonAI Agent / Claude / Ollama + any TTS | [Custom Pipeline](https://ui.praison.ai/docs/features/realtime-voice/custom-pipeline.md) |

## Quick Start (One Line to Enable)

Use `aiui.create_realtime_manager()` with any provider ID and pass it to `aiui.set_realtime_manager()`:

```python
import praisonaiui as aiui

# Pick any built-in provider:
# "openai", "gemini", "xai", "azure", "elevenlabs",
# "deepgram", "groq", "assemblyai", "cartesia", "pipeline"
aiui.set_realtime_manager(aiui.create_realtime_manager("openai"))

@aiui.reply
async def on_message(message: str):
    await aiui.say(f"You said: {message}")
```

Run your app:

```bash
export OPENAI_API_KEY="sk-..."
aiui run app.py
```

The chat composer automatically shows:
- **Live Voice button** (waveform icon) — opens a full-duplex conversation bar with live audio bars, Mute/Unmute, Interrupt (barge-in), and End Call (`Esc`).
- **Microphone button** (when the provider supports `transcribe()`) — push-to-talk dictation into the message box (see [Voice input](https://ui.praison.ai/docs/features/realtime-voice-input.md)).

## Architecture

```mermaid
flowchart LR
    B["Browser Chat Composer\n(lazy VoiceInput + LiveVoice)"]
    B -->|"WebRTC SDP\nPOST /api/realtime/sdp"| S["PraisonAIUI Server\nRealtimeFeature"]
    B <-->|"Bidirectional PCM16 WS\n/ws/realtime/{session_id}"| S
    S --> M["RealtimeProtocol Manager"]
    M --> P1["OpenAI / Azure\n(WebRTC)"]
    M --> P2["Gemini / xAI / ElevenLabs / Deepgram\n(Native Audio WS)"]
    M --> P3["Groq / AssemblyAI / Cartesia / Pipeline\n(STT -> PraisonAI Agent -> TTS)"]
```

## HTTP & WebSocket API

All realtime routes sit behind PraisonAIUI's authentication middlewares (`AUTH_ENFORCE`, `require_auth`, `AIUI_REQUIRE_TOKEN`) and single-use WebSocket tickets (`POST /api/auth/ws-ticket`).

| Endpoint | Method / Protocol | Purpose |
|---|---|---|
| `/api/realtime/providers` | `GET` | List all registered providers, active provider, voices, and configuration status |
| `/api/realtime/voice` | `GET` | Active composer capabilities (`enabled`, `live_enabled`, `provider`, `transport`, `model`, `voice`) |
| `/api/realtime/session` | `POST` | Create a realtime voice session (returns `session_id`, transport, sample rates) |
| `/api/realtime/session/{session_id}` | `DELETE` | Close a realtime session and release upstream sockets |
| `/api/realtime/sdp` | `POST` | Exchange browser WebRTC SDP offer (`application/sdp`) for provider SDP answer |
| `/api/realtime/transcribe` | `POST` | Push-to-talk transcription of one recorded audio clip (`audio/*`) |
| `/ws/realtime/{session_id}` | `WebSocket` | Full-duplex binary PCM16 + JSON frames (`audio_chunk`, `audio_commit`, `interrupt`, `text`, `tool_call`, `ping`) |

## Registering a Custom Provider

```python
import praisonaiui as aiui

class MyVoiceProvider(aiui.PipelineRealtimeManager):
    provider_name = "my-voice"

aiui.register_realtime_provider("my-voice", MyVoiceProvider)
aiui.set_realtime_manager(aiui.create_realtime_manager("my-voice"))
```

## Related pages

- [xAI Grok Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/xai.md)
- [OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/openai.md)
- [Azure OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/azure.md)

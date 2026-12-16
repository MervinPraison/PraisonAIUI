# Custom Voice Pipeline (Any LLM / Agent)

> Mix and match any STT, any PraisonAI Agent (Claude, Ollama, multi-agent teams), and any TTS over PraisonAIUI's bidirectional voice protocol.

Want realtime voice powered by **Anthropic Claude**, **local Ollama / vLLM**, or a **multi-agent PraisonAI workflow** with your exact choice of speech-to-text and text-to-speech? Use `PipelineRealtimeManager`.

`PipelineRealtimeManager` handles PCM16 microphone buffering, WAV packaging, WebSocket streaming, live transcript events, and instant barge-in cancellation automatically — you only plug in `stt`, `responder`, and `tts`.

## Quick Start (Uses Your `@aiui.reply` or PraisonAI Agent)

```python
import praisonaiui as aiui

groq = aiui.GroqRealtimeManager()
cartesia = aiui.CartesiaRealtimeManager()

aiui.set_realtime_manager(
    aiui.PipelineRealtimeManager(
        stt=lambda audio, mime: groq.transcribe(audio, mime_type=mime),
        # responder defaults to your active @aiui.reply or PraisonAI Agent!
        tts=lambda text, voice: cartesia.synthesize_pcm(text, voice=voice),
    )
)

@aiui.reply
async def on_message(message: str):
    # Works with Anthropic Claude, Ollama, PraisonAI Agents, tools, memory, etc.
    await aiui.say(f"Agent processed: {message}")
```

## Fully Custom Local / Offline Example

Zero cloud keys needed — plug in `faster-whisper`, Ollama, and Piper / Kokoro TTS:

```python
import praisonaiui as aiui

async def local_stt(audio_wav: bytes, mime_type: str) -> str:
    # Run faster-whisper / whisper.cpp on audio_wav
    return "What is on my calendar?"

async def local_agent(prompt: str, session_id: str) -> str:
    # Call local Ollama / PraisonAI Agent
    return f"Local agent reply to: {prompt}"

async def local_tts(text: str, voice: str) -> tuple[bytes, int]:
    # Return raw signed 16-bit little-endian PCM bytes and sample rate (e.g. 24000)
    return b"", 24000

aiui.set_realtime_manager(
    aiui.PipelineRealtimeManager(
        stt=local_stt,
        responder=local_agent,
        tts=local_tts,
    )
)
```

## Migrating from Low-Level Audio Chunk Hooks

| Low-Level Audio Hook Pattern | PraisonAIUI Equivalent |
|---|---|
| `config.toml` `audio.enabled = true` | `aiui.set_realtime_manager(...)` |
| Manual `on_audio_start` / `on_audio_chunk` / `on_audio_end` + custom upstream bridge | Built-in `OpenAIRealtimeManager`, `GeminiLiveRealtimeManager`, `XAIRealtimeManager`, `ElevenLabsRealtimeManager`, `DeepgramRealtimeManager`, or `PipelineRealtimeManager` |
| Manual `send_audio_chunk()` / `send_audio_interrupt()` emitters | Handled automatically by `RealtimeFeature`'s bidirectional `/ws/realtime/{session_id}` + `PcmStreamPlayer` |
| Custom `AudioPresence` canvas component | Built-in token-themed 5-bar Audio Presence visualizer in the chat composer |

## Registering Your Own Provider ID

```python
import praisonaiui as aiui

class MyCompanyVoice(aiui.PipelineRealtimeManager):
    provider_name = "my-company"
    default_voice = "studio-1"

aiui.register_realtime_provider("my-company", MyCompanyVoice)
aiui.set_realtime_manager(aiui.create_realtime_manager("my-company"))
```

## Related pages

- [Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice.md)
- [Cartesia Sonic-2 Voice](https://ui.praison.ai/docs/features/realtime-voice/cartesia.md)
- [Google Gemini Live Voice](https://ui.praison.ai/docs/features/realtime-voice/gemini.md)

# Cartesia Sonic-2 Voice

> Ultra-low-latency Cartesia Sonic-2 PCM16 voice synthesis paired with PraisonAI agents in PraisonAIUI.

Stream studio-quality, ultra-low-latency **Cartesia Sonic-2** speech directly as raw 24 kHz `pcm_s16le` audio from your **PraisonAI Agent** (or `@aiui.reply` callback) into the browser's gapless Web Audio player.

## Prerequisites

```bash
pip install "aiui[praisonai]" httpx
export CARTESIA_API_KEY="..."
# Plus an STT key (e.g. OPENAI_API_KEY, GROQ_API_KEY, or DEEPGRAM_API_KEY)
export OPENAI_API_KEY="sk-..."
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.CartesiaRealtimeManager(
        model="sonic-2",
        voice="a0e99841-438c-4a64-b679-ae501e7d6091",  # Barbershop Man (or any Cartesia voice UUID)
    )
)

@aiui.reply
async def on_message(message: str):
    await aiui.say(f"Spoken with Cartesia Sonic-2: {message}")
```

Run the server:

```bash
aiui run app.py
```

## Pairing with Groq or Deepgram STT

Swap in any STT manager via the `stt` parameter so you don't need an OpenAI key at all:

```python
import praisonaiui as aiui

groq = aiui.GroqRealtimeManager()

aiui.set_realtime_manager(
    aiui.CartesiaRealtimeManager(
        stt=lambda audio, mime: groq.transcribe(audio, mime_type=mime),
        voice="a0e99841-438c-4a64-b679-ae501e7d6091",
    )
)
```

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `sonic-2` | Cartesia model ID (`sonic-2`, `sonic-turbo`) |
| `voice` | `a0e99841-438c-4a64-b679-ae501e7d6091` | Cartesia voice UUID |
| `stt` | `OpenAIRealtimeManager.transcribe` | Optional `async def(audio_bytes, mime_type) -> str` |
| `responder` | Active PraisonAI provider / `@aiui.reply` | Optional custom `async def(prompt, session_id) -> str` |
| `api_key` | `CARTESIA_API_KEY` | Cartesia API key |

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("cartesia")
)
```

## Related pages

- [Groq Ultra-Fast Voice](https://ui.praison.ai/docs/features/realtime-voice/groq.md)
- [Deepgram Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/deepgram.md)
- [AssemblyAI Voice](https://ui.praison.ai/docs/features/realtime-voice/assemblyai.md)

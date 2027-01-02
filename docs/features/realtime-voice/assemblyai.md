# AssemblyAI Voice

> High-accuracy AssemblyAI Universal speech-to-text paired with PraisonAI agents and pluggable TTS in PraisonAIUI.

Pair **AssemblyAI's Universal** speech recognition with any **PraisonAI Agent** (or `@aiui.reply` handler) and optional TTS synthesis for both live voice conversations and push-to-talk dictation.

## Prerequisites

```bash
pip install "aiui[praisonai]" httpx
export ASSEMBLYAI_API_KEY="..."
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.AssemblyAIRealtimeManager(
        model="universal",
    )
)

@aiui.reply
async def on_message(message: str):
    await aiui.say(f"AssemblyAI heard: {message}")
```

Run the server:

```bash
aiui run app.py
```

## Pairing with Spoken TTS Output

Pass any async `tts(text, voice) -> (pcm16_bytes, sample_rate)` callback (such as Cartesia Sonic-2 or OpenAI TTS) to hear your PraisonAI agent speak replies back in real time:

```python
import praisonaiui as aiui

cartesia = aiui.CartesiaRealtimeManager()

aiui.set_realtime_manager(
    aiui.AssemblyAIRealtimeManager(
        tts=lambda text, voice: cartesia.synthesize_pcm(text, voice=voice),
    )
)
```

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `universal` | AssemblyAI speech model (`universal`, `nano`) |
| `responder` | Active PraisonAI provider / `@aiui.reply` | Optional custom `async def(prompt, session_id) -> str` |
| `tts` | `None` | Optional `async def(text, voice) -> tuple[bytes, int]` returning raw PCM16 + sample rate |
| `api_key` | `ASSEMBLYAI_API_KEY` | AssemblyAI API key |

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("assemblyai")
)
```

## Related pages

- [Cartesia Sonic-2 Voice](https://ui.praison.ai/docs/features/realtime-voice/cartesia.md)
- [Deepgram Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/deepgram.md)
- [Groq Ultra-Fast Voice](https://ui.praison.ai/docs/features/realtime-voice/groq.md)

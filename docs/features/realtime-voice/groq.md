# Groq Ultra-Fast Voice

> Sub-300 ms Whisper Large v3 Turbo transcription, PraisonAI agent responses, and Orpheus TTS with Groq in PraisonAIUI.

Build blazing-fast voice agents with **Groq's `whisper-large-v3-turbo`** speech-to-text, your **PraisonAI Agent** (or `@aiui.reply` callback), and **Groq Orpheus TTS** (`canopylabs/orpheus-v1-english`) streamed over PraisonAIUI's bidirectional `/ws/realtime/{session_id}` protocol.

## Prerequisites

```bash
pip install "aiui[praisonai]" httpx
export GROQ_API_KEY="gsk_..."
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.GroqRealtimeManager(
        model="whisper-large-v3-turbo",
        tts_model="canopylabs/orpheus-v1-english",
        voice="autumn",
    )
)

@aiui.reply
async def on_message(message: str):
    await aiui.say(f"Groq voice received: {message}")
```

Run the server:

```bash
aiui run app.py
```

Click **Live Voice** to converse using your PraisonAI agent or `@aiui.reply` handler, or click the **Microphone** icon for ultra-fast Groq Whisper dictation.

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `whisper-large-v3-turbo` | Groq Whisper STT model (`whisper-large-v3-turbo`, `whisper-large-v3`) |
| `tts_model` | `canopylabs/orpheus-v1-english` | Groq TTS model |
| `voice` | `autumn` | Output voice (`autumn`, `diana`, `hannah`, `austin`, `daniel`, `troy`) |
| `responder` | Active PraisonAI provider / `@aiui.reply` | Optional custom `async def(prompt, session_id) -> str` |
| `api_key` | `GROQ_API_KEY` | Groq API key |

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("groq", voice="diana")
)
```

## Related pages

- [Cartesia Sonic-2 Voice](https://ui.praison.ai/docs/features/realtime-voice/cartesia.md)
- [AssemblyAI Voice](https://ui.praison.ai/docs/features/realtime-voice/assemblyai.md)
- [ElevenLabs Conversational AI Voice](https://ui.praison.ai/docs/features/realtime-voice/elevenlabs.md)

# ElevenLabs Conversational AI Voice

> Ultra-realistic realtime voice conversations and Scribe speech-to-text with ElevenLabs in PraisonAIUI.

Connect PraisonAIUI to **ElevenLabs Conversational AI** using server-side signed WebSocket URLs (keeping `ELEVENLABS_API_KEY` private on the server), plus **ElevenLabs Scribe** (`scribe_v1`) for push-to-talk dictation.

## Prerequisites

```bash
pip install "aiui[praisonai]" websockets httpx
export ELEVENLABS_API_KEY="sk_..."
export ELEVENLABS_AGENT_ID="agent_..."
```

Create a Conversational AI agent in the ElevenLabs dashboard and copy its Agent ID into `ELEVENLABS_AGENT_ID`.

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.ElevenLabsRealtimeManager(
        agent_id="agent_...",  # or read from ELEVENLABS_AGENT_ID
    )
)

@aiui.reply
async def on_message(message: str):
    await aiui.say(f"Handled text message: {message}")
```

Run the server:

```bash
aiui run app.py
```

Click the **Live Voice** button for full-duplex conversation with your ElevenLabs agent, or click the **Microphone** button for push-to-talk transcription with ElevenLabs Scribe.

## Options

| Parameter | Default | Description |
|---|---|---|
| `agent_id` | `ELEVENLABS_AGENT_ID` | ElevenLabs Conversational AI agent ID |
| `api_key` | `ELEVENLABS_API_KEY` | ElevenLabs API key |
| `voice` | `Rachel` | Metadata label for the configured agent voice |

## How It Works

1. When a live voice session starts, the server requests a single-use signed WebSocket URL from `GET https://api.elevenlabs.io/v1/convai/conversation/get_signed_url`.
2. PraisonAIUI bridges 16 kHz PCM16 audio bidirectionally, automatically answers ElevenLabs `ping` keepalives with `pong`, forwards `user_transcript` and `agent_response` transcripts, and flushes browser playback immediately on `interruption` events.
3. Push-to-talk clips sent to `POST /api/realtime/transcribe` are transcribed via `POST https://api.elevenlabs.io/v1/speech-to-text` (`scribe_v1`).

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("elevenlabs", agent_id="agent_...")
)
```

## Related pages

- [OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/openai.md)
- [Azure OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/azure.md)
- [xAI Grok Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/xai.md)

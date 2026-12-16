# OpenAI Realtime Voice

> Sub-200 ms WebRTC speech-to-speech conversations and speech-to-text dictation with OpenAI Realtime in PraisonAIUI.

Use OpenAI's native Realtime API (`gpt-realtime`, `gpt-realtime-mini`, `gpt-4o-realtime-preview`) over low-latency **WebRTC** directly from the PraisonAIUI chat composer, with server-side ephemeral token minting (`POST /v1/realtime/client_secrets`) and unified SDP relay (`POST /v1/realtime/calls`) so your `OPENAI_API_KEY` never touches the browser.

## Prerequisites

```bash
pip install "aiui[praisonai]" openai httpx
export OPENAI_API_KEY="sk-..."
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.OpenAIRealtimeManager(
        model="gpt-realtime-mini",
        voice="marin",
        instructions="You are a concise, helpful PraisonAI voice assistant.",
        transcribe_model="gpt-4o-mini-transcribe",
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

Open the chat page and click the **Live Voice** waveform icon to start a real-time WebRTC conversation, or click the **Microphone** icon for push-to-talk dictation.

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `gpt-realtime-mini` | Realtime model (`gpt-realtime`, `gpt-realtime-mini`, `gpt-4o-realtime-preview`, `gpt-4o-mini-realtime-preview`) |
| `voice` | `marin` | Output voice: `alloy`, `ash`, `ballad`, `coral`, `echo`, `sage`, `shimmer`, `verse`, `marin`, `cedar` |
| `instructions` | `"You are a helpful, concise voice assistant."` | System prompt sent in the WebRTC session config |
| `transcribe_model` | `gpt-4o-mini-transcribe` | Speech-to-text model for push-to-talk dictation and user transcripts (`gpt-4o-mini-transcribe`, `whisper-1`) |

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `OPENAI_API_KEY` | Yes | Your OpenAI API key |
| `OPENAI_BASE_URL` | No | Optional OpenAI-compatible base URL (defaults to `https://api.openai.com/v1`) |

## How It Works

1. Browser captures the microphone and creates a WebRTC SDP offer plus the `oai-events` data channel.
2. Browser sends the SDP offer to `POST /api/realtime/sdp` (authenticated with PraisonAIUI's normal session/token guard).
3. `OpenAIRealtimeManager.exchange_sdp()` relays the offer and server-side session config to OpenAI's `/v1/realtime/calls` endpoint and returns the SDP answer.
4. Audio streams peer-to-peer over WebRTC; live user/assistant transcripts and barge-in `response.cancel` events flow over the data channel.

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("openai", model="gpt-realtime", voice="coral")
)
```

## Related pages

- [Azure OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/azure.md)
- [Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice.md)
- [ElevenLabs Conversational AI Voice](https://ui.praison.ai/docs/features/realtime-voice/elevenlabs.md)

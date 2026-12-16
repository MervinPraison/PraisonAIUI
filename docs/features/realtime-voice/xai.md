# xAI Grok Voice Agent

> Full-duplex realtime voice conversations powered by xAI Grok Voice Agent API in PraisonAIUI.

Stream live bidirectional audio to **xAI's Grok Voice Agent API** (`wss://api.x.ai/v1/realtime`) with server-side VAD, instant barge-in interruption, and Grok's expressive voice roster (`Ara`, `Rex`, `Sal`, `Eve`, `Leo`).

## Prerequisites

```bash
pip install "aiui[praisonai]" websockets
export XAI_API_KEY="xai-..."
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.XAIRealtimeManager(
        voice="Ara",
        instructions="You are Grok inside PraisonAIUI. Keep spoken answers crisp and witty.",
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

Click the **Live Voice** button in the chat composer to talk to Grok in real time.

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `grok-2-realtime` | xAI realtime voice model |
| `voice` | `Ara` | Voice preset: `Ara`, `Rex`, `Sal`, `Eve`, `Leo` |
| `instructions` | `"You are a helpful, concise voice assistant."` | System prompt sent in `session.update` |
| `api_key` | `None` | Optional override for `XAI_API_KEY` |

## Audio Format & Protocol

- **Input / Output**: 24 kHz mono signed 16-bit PCM over authenticated `/ws/realtime/{session_id}` bridged server-side to `wss://api.x.ai/v1/realtime` so `XAI_API_KEY` stays strictly on the server.
- **Barge-in**: Speaking over the assistant or clicking **Interrupt** cancels active playback and sends `response.cancel` upstream.

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("xai", voice="Rex")
)
```

## Related pages

- [Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice.md)
- [Google Gemini Live Voice](https://ui.praison.ai/docs/features/realtime-voice/gemini.md)
- [Azure OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/azure.md)

# Deepgram Voice Agent

> Real-time Nova-3 speech-to-text, pluggable LLM, and Aura-2 text-to-speech over a single Deepgram WebSocket in PraisonAIUI.

Connect PraisonAIUI to **Deepgram's Voice Agent API** (`wss://agent.deepgram.com/v1/agent/converse`), combining **Nova-3** speech recognition, your choice of LLM (`open_ai`, `anthropic`, `google`, `groq`), and **Aura-2** neural voices over one ultra-low-latency PCM16 WebSocket — plus Nova-3 push-to-talk dictation.

## Prerequisites

```bash
pip install "aiui[praisonai]" websockets httpx
export DEEPGRAM_API_KEY="..."
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.DeepgramRealtimeManager(
        model="nova-3",
        voice="aura-2-thalia-en",
        think_provider="open_ai",
        think_model="gpt-4o-mini",
        instructions="You are a concise PraisonAI voice assistant.",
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

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `nova-3` | Deepgram STT model (`nova-3`, `nova-2`) |
| `voice` | `aura-2-thalia-en` | Deepgram Aura-2 voice (`aura-2-thalia-en`, `aura-2-orpheus-en`, `aura-2-luna-en`, `aura-2-arcas-en`) |
| `think_provider` | `open_ai` | Deepgram think provider (`open_ai`, `anthropic`, `google`, `groq`) |
| `think_model` | `gpt-4o-mini` | LLM model name for the chosen `think_provider` |
| `instructions` | `"You are a helpful, concise voice assistant."` | System prompt for the voice agent |
| `api_key` | `DEEPGRAM_API_KEY` | Deepgram API key |

## Audio Format & Protocol

- **Input**: 16 kHz raw binary `linear16` PCM streamed directly to Deepgram.
- **Output**: 24 kHz raw binary `linear16` PCM streamed back to the browser with instant flush on `UserStartedSpeaking` barge-in events.
- **Dictation**: Push-to-talk recordings use `POST https://api.deepgram.com/v1/listen?model=nova-3&smart_format=true`.

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("deepgram", voice="aura-2-orpheus-en")
)
```

## Related pages

- [Google Gemini Live Voice](https://ui.praison.ai/docs/features/realtime-voice/gemini.md)
- [Cartesia Sonic-2 Voice](https://ui.praison.ai/docs/features/realtime-voice/cartesia.md)
- [xAI Grok Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/xai.md)

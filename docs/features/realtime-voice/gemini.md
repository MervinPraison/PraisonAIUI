# Google Gemini Live Voice

> Native bidirectional audio conversations and speech-to-text with Google Gemini Multimodal Live API in PraisonAIUI.

Connect PraisonAIUI directly to Google's **Gemini Multimodal Live API** (`gemini-2.5-flash-native-audio-latest`) over a full-duplex PCM16 WebSocket bridge with built-in voice activity detection, instant barge-in interruption, tool calling, and Gemini speech-to-text dictation.

## Prerequisites

```bash
pip install "aiui[praisonai]" websockets httpx
export GEMINI_API_KEY="AIza..."
```

> `GOOGLE_API_KEY` is also accepted if `GEMINI_API_KEY` is not set.

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.GeminiLiveRealtimeManager(
        model="gemini-2.5-flash-native-audio-latest",
        voice="Puck",
        instructions="You are a helpful PraisonAI assistant. Keep spoken replies brief.",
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

Click the **Live Voice** button in the chat composer to start speaking directly with Gemini Live, or click the **Microphone** icon for push-to-talk transcription powered by `gemini-2.5-flash`.

## Options

| Parameter | Default | Description |
|---|---|---|
| `model` | `gemini-2.5-flash-native-audio-latest` | Gemini Live native audio model (`gemini-2.5-flash-native-audio-latest`, `gemini-2.5-flash-native-audio-preview-12-2025`, `gemini-3.1-flash-live-preview`) |
| `voice` | `Puck` | Prebuilt Gemini voice: `Puck`, `Charon`, `Kore`, `Fenrir`, `Aoede` |
| `instructions` | `"You are a helpful, concise voice assistant."` | System instruction sent in Gemini's `setup` frame |
| `api_key` | `None` | Optional override for `GEMINI_API_KEY` / `GOOGLE_API_KEY` |

## Audio Format & Protocol

- **Input**: 16 kHz mono signed 16-bit PCM (`audio/pcm;rate=16000`), automatically resampled in the browser from the user's microphone.
- **Output**: 24 kHz mono signed 16-bit PCM streamed gaplessly via Web Audio API with immediate buffer flush on Gemini `serverContent.interrupted` barge-in events.
- **Tool Calling**: Gemini `toolCall.functionCalls` frames are automatically dispatched via PraisonAIUI's `ToolResolver` and answered with `toolResponse` frames.

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("gemini", voice="Kore")
)
```

## Related pages

- [xAI Grok Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/xai.md)
- [Deepgram Voice Agent](https://ui.praison.ai/docs/features/realtime-voice/deepgram.md)
- [OpenAI Realtime Voice](https://ui.praison.ai/docs/features/realtime-voice/openai.md)

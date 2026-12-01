---
title: Azure OpenAI Realtime Voice
description: Enterprise WebRTC realtime voice conversations with Azure OpenAI Realtime deployments in PraisonAIUI.
---

# Azure OpenAI Realtime Voice

Run low-latency **WebRTC** speech-to-speech conversations against your private **Azure OpenAI Realtime** deployment with enterprise data residency and server-side ephemeral token minting.

## Prerequisites

```bash
pip install "aiui[praisonai]" openai httpx
export AZURE_OPENAI_ENDPOINT="https://<your-resource>.openai.azure.com"
export AZURE_OPENAI_API_KEY="..."
export AZURE_OPENAI_DEPLOYMENT="gpt-realtime"
export AZURE_OPENAI_REGION="eastus2"
```

## Quick Start

Save as `app.py`:

```python
import praisonaiui as aiui

aiui.set_realtime_manager(
    aiui.AzureOpenAIRealtimeManager(
        deployment="gpt-realtime",
        region="eastus2",
        voice="alloy",
        instructions="You are an enterprise PraisonAI voice assistant.",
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
| `endpoint` | `AZURE_OPENAI_ENDPOINT` | Azure OpenAI resource endpoint URL |
| `api_key` | `AZURE_OPENAI_API_KEY` | Azure OpenAI resource API key |
| `deployment` | `AZURE_OPENAI_DEPLOYMENT` or `gpt-realtime` | Your Azure Realtime deployment name |
| `region` | `AZURE_OPENAI_REGION` or `eastus2` | Azure region serving `/v1/realtimertc` (e.g. `eastus2`, `swedencentral`) |
| `api_version` | `2025-04-01-preview` | Azure Realtime sessions API version |
| `voice` | `alloy` | Output voice (`alloy`, `ash`, `ballad`, `coral`, `echo`, `sage`, `shimmer`, `verse`, `marin`, `cedar`) |

## Push-to-Talk Dictation

`AzureOpenAIRealtimeManager` inherits `transcribe()` from `OpenAIRealtimeManager`, so the **Microphone** button calls OpenAI's speech-to-text endpoint with `OPENAI_API_KEY` (and `OPENAI_BASE_URL`), not your Azure resource. Set `OPENAI_API_KEY` to use dictation; live voice only needs the Azure variables.

## How It Works

1. `AzureOpenAIRealtimeManager.create_session()` mints a short-lived ephemeral token from `{endpoint}/openai/realtimeapi/sessions?api-version=...`.
2. `exchange_sdp()` exchanges the browser's WebRTC SDP offer with `https://{region}.realtimeapi-preview.ai.azure.com/v1/realtimertc?model={deployment}` using the ephemeral token.
3. Your permanent `AZURE_OPENAI_API_KEY` never leaves the server.

## Factory Shorthand

```python
aiui.set_realtime_manager(
    aiui.create_realtime_manager("azure", deployment="gpt-realtime", region="swedencentral")
)
```

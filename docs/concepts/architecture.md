# Architecture

> PraisonAIUI is a Python package (PyPI aiui, import praisonaiui) with a Starlette + Uvicorn server and two frontends:

## Overview

PraisonAIUI is a Python package (PyPI `aiui`, import `praisonaiui`) with a
Starlette + Uvicorn server and two frontends:

| Part | What it is |
|------|------------|
| CLI (`aiui`) | `aiui run app.py` starts the server; `aiui build` compiles a YAML docs site into static JSON manifests |
| Server (`server.py`, `features/`) | HTTP routes, the chat WebSocket, and one feature module per domain (sessions, agents, theme, attachments, ...) |
| Providers | `@aiui.reply` callbacks or the PraisonAI provider turn a message into `RunEvent`s (see [Providers](https://ui.praison.ai/docs/concepts/providers.md)) |
| React app shell (`style: app`) | The default of `create_app()`, `aiui run`, and apps with `@aiui.page` (see [React app shell](https://ui.praison.ai/docs/features/react-shell.md)), alongside the `chat`, `agents`, `playground` and `docs` styles |
| Legacy `dashboard` style | The opt-in vanilla-JS dashboard (`--style dashboard` or `style: dashboard`; `templates/frontend/plugins/`), kept working for backwards compatibility |
| Plugins | First-party pages and features are catalog records; third-party packages use the `praisonaiui.plugins` entry point (see [Plugins](https://ui.praison.ai/docs/features/plugins.md)) |

The data flow of a docs site is `YAML config → Pydantic models → compiler →
JSON manifests → React`. The layer map, the numbered rules, and the architecture
decision records live in the repository at
[ARCHITECTURE.md](https://github.com/MervinPraison/PraisonAIUI/blob/main/ARCHITECTURE.md)
and [`docs/adr/`](https://github.com/MervinPraison/PraisonAIUI/tree/main/docs/adr).

## AG-UI Protocol vs Gateway Integration

With the praisonai backend, PraisonAIUI has **two complementary integration
layers**. They solve different problems and run side-by-side.

### Protocol Stack

```mermaid
graph TD
    subgraph "PraisonAIUI Frontend (React SPA)"
        CHAT["Chat Panel"]
        DASH["Admin Dashboard"]
    end

    subgraph "praisonai-package Backend"
        AGUI["AGUI Class<br/>POST /agui<br/>SSE streaming"]
        GW["WebSocketGateway<br/>REST + WebSocket<br/>Bot management"]
    end

    CHAT -->|"WebSocket / SSE<br/>(RunEvent protocol)"| GW
    CHAT -.->|"AG-UI (optional)<br/>POST /agui"| AGUI
    DASH -->|"REST API<br/>(/api/channels, /api/nodes)"| GW
```

AG-UI sits alongside MCP and A2A in the agentic protocol stack:

| Protocol | Purpose |
|----------|---------|
| **MCP** | Gives agents tools |
| **A2A** | Agent-to-agent communication |
| **AG-UI** | Agent-to-user-interface (streaming) |
| **Gateway** | Infrastructure management (channels, nodes, instances) |

### AG-UI — The Conversation Layer

[AG-UI](https://ag-ui.com/) is an **open, event-based protocol** by CopilotKit that standardizes how agent backends stream events to frontends. PraisonAI implements it at `praisonaiagents/ui/agui/`.

**What it does:** Streams ~16 standard event types (text deltas, tool calls, state sync, generative UI) over SSE.

**Who uses it:** LangGraph, CrewAI, Google ADK, Microsoft Agent Framework, AWS Strands, Mastra, Pydantic AI, LlamaIndex, AG2, and PraisonAI.

#### Usage

```python
from praisonaiagents import Agent
from praisonaiagents.ui.agui import AGUI
from fastapi import FastAPI

agent = Agent(name="Assistant", role="Helper", goal="Help users")
agui = AGUI(agent=agent)

app = FastAPI()
app.include_router(agui.get_router())
# → POST /agui  (SSE streaming, AG-UI protocol)
# → GET  /status (agent availability)
```

**Frontend compatibility:** CopilotKit, or any AG-UI-compatible client.

### Gateway Integration — The Operations Layer

The gateway integration connects PraisonAIUI's dashboard features to the live `WebSocketGateway` backend for infrastructure management.

**What it does:** CRUD for channels, nodes, instances; live bot status; heartbeat monitoring.

#### How It Works

```mermaid
sequenceDiagram
    participant S as AIUIGateway.start()
    participant R as _gateway_ref singleton
    participant C as channels.py
    participant N as nodes.py
    participant G as WebSocketGateway

    S->>R: set_gateway(ws_gateway)
    C->>R: get_gateway()
    R-->>C: returns WebSocketGateway
    C->>G: health()
    G-->>C: Live bot status
    N->>R: get_gateway()
    R-->>N: returns WebSocketGateway
    N->>G: health()
    G-->>N: Agent/session counts
```

#### Key Files

| File | Purpose |
|------|---------|
| `features/_gateway_ref.py` | Thread-safe singleton holding reference to the live gateway |
| `features/channels.py` | Channel CRUD + live status enrichment from gateway |
| `features/nodes.py` | Node CRUD + gateway health enrichment |
| `integration.py` | Calls `set_gateway()` on start, clears on stop |
| `config_store.py` | Unified `~/.praisonaiui/config.yaml` — single source of truth for all feature state |

#### API Endpoints

| Endpoint | Methods | Description |
|----------|---------|-------------|
| `/api/channels` | GET, POST | List/create channels |
| `/api/channels/{id}` | GET, PUT, DELETE | Channel CRUD |
| `/api/channels/{id}/toggle` | POST | Enable/disable |
| `/api/channels/{id}/status` | GET | Live running status |
| `/api/channels/{id}/restart` | POST | Restart a channel bot |
| `/api/channels/{id}/test` | POST | Test connectivity of a channel bot |
| `/api/channels/platforms` | GET | Supported platforms |
| `/api/nodes` | GET, POST | List/register nodes |
| `/api/nodes/{id}` | GET, PUT, DELETE | Node CRUD |
| `/api/nodes/{id}/status` | GET | Node status + gateway enrichment |
| `/api/nodes/{id}/agents` | GET, PUT | Agent bindings |
| `/api/instances` | GET | Connected instances |
| `/api/instances/heartbeat` | POST | Presence heartbeat |

### Using Both Together

`AIUIGateway.start()` in `integration.py` mounts the gateway and dashboard REST API on one server. Chat uses the built-in WebSocket/SSE `RunEvent` protocol; AG-UI is mounted separately via `AguiFeature` when enabled:

```python
from praisonaiui.integration import AIUIGateway
from praisonaiagents import Agent

gateway = AIUIGateway(port=8080, static_dir="./dist")
agent = Agent(name="assistant", instructions="You are helpful.")
gateway.register_agent(agent)

await gateway.start()
# Chat:  POST /run, WS /api/chat/ws  → RunEvent streaming (built-in)
# AG-UI: POST /agui, GET /agui/status → CopilotKit-compatible SSE (AguiFeature)
# Admin: GET  /api/channels            → Gateway REST API
# Admin: GET  /api/nodes               → Gateway REST API
# WS:    /ws                           → Legacy gateway WebSocket
# A2UI:  GET/POST /api/surfaces/*      → Agent-driven surfaces (SurfaceFeature)
```

### Summary

| | AG-UI (`/agui`) | Gateway (`/api/*`) |
|---|---|---|
| **Layer** | Conversation | Operations |
| **Transport** | SSE (server-sent events) | REST + WebSocket |
| **Purpose** | Stream agent responses to users | Manage channels, nodes, instances |
| **Frontend** | CopilotKit / AG-UI clients | PraisonAIUI React dashboard |
| **Protocol** | Open standard (~16 event types) | Internal REST API |

## Related pages

- [AG-UI Protocol](https://ui.praison.ai/docs/features/agui.md)
- [Apps, Components & A2UI Examples](https://ui.praison.ai/docs/examples/app-and-components.md)
- [Feature Protocols](https://ui.praison.ai/docs/features/protocols.md)

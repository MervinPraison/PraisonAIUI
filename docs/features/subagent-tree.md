# Subagent Tree View

Visualize **agent hierarchies** — see which agents spawn subagents, track their status, and monitor the full execution tree.

## Quick Start

```bash
# Get the subagent tree for a session
curl http://localhost:8000/api/subagents/my-session

# List all spawns across sessions
curl http://localhost:8000/api/subagents
```

## How It Works

```mermaid
graph TD
    A["Orchestrator"] --> B["Researcher"]
    A --> C["Writer"]
    A --> D["Coder"]
    B --> E["Web Searcher"]
    C --> F["Editor"]
```

Each spawn is a record of parent agent, child agent and session in the
server's `SubagentManager`:

1. When `praisonaiagents` is installed, the manager subscribes to its `handoff`
   hook, so every agent handoff is recorded (parent, child and session id come
   from the hook payload; missing values become `parent`, `child` and
   `default`).
2. Your own code can record spawns with `register_spawn()`.
3. The tree for a session is built from its spawn records; an agent that is
   never a child is a root.

4. When the SDK fires its `subagent_stop` hook, the matching running record is
   marked `completed` or `failed`.
5. `POST /api/subagents` (or `mgr.spawn()`) runs a subagent through the active
   provider, in the background by default, so the caller stays unblocked.

Records are kept in memory and cleared on restart. `status` is one of
`running`, `completed`, `failed` or `cancelled`.

## Background subagents

```bash
# Spawn (returns 202 immediately; add "background": false to wait for the reply)
curl -X POST http://localhost:8000/api/subagents \
  -H 'Content-Type: application/json' \
  -d '{"task": "Audit the auth routes", "session_id": "my-session", "agent_name": "auditor"}'

# Inspect, follow up, cancel
curl http://localhost:8000/api/subagents/item/sub_1234abcd
curl -X POST http://localhost:8000/api/subagents/item/sub_1234abcd/messages \
  -H 'Content-Type: application/json' -d '{"content": "Also check the WebSocket"}'
curl -X POST http://localhost:8000/api/subagents/item/sub_1234abcd/cancel
```

Follow-up turns to one subagent run one at a time; cancelling stops the
running turn and any queued ones. The same operations are available as
`aiui subagents list|spawn|get|send|cancel` and as the MCP tools
`aiui_list_subagents`, `aiui_spawn_subagent`, `aiui_get_subagent`,
`aiui_send_subagent_message` and `aiui_cancel_subagent`.

## Configuration

```python
from praisonaiui.features.subagents import get_subagent_manager

mgr = get_subagent_manager()  # the instance the REST API reads

# Register a spawn event
spawn_id = mgr.register_spawn(
    parent_agent="orchestrator",
    child_agent="researcher",
    session_id="my-session",
)

# Get the tree
tree = mgr.get_tree("my-session")
# {
#   "session_id": "my-session",
#   "roots": [{"name": "orchestrator", "children": [{"name": "researcher", ...}]}],
#   "total_spawns": 1
# }
```

## REST API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/subagents` | GET | Spawn records (`spawns`, `subagents`, `running_count`, `summary`, `default_mode`); filters `?session_id=`, `?status=` |
| `/api/subagents` | POST | Spawn a subagent (`task`, `session_id`, `agent_name`, `background`) |
| `/api/subagents/item/{subagent_id}` | GET | One subagent with output and messages |
| `/api/subagents/item/{subagent_id}/messages` | POST | Send a follow-up (`content`, `run`, `background`) |
| `/api/subagents/item/{subagent_id}/cancel` | POST | Cancel a running subagent |
| `/api/subagents/{session_id}` | GET | Get tree for a session |

### Get Tree

```bash
curl http://localhost:8000/api/subagents/my-session
```

```json
{
  "session_id": "my-session",
  "roots": [
    {
      "name": "orchestrator",
      "children": [
        {"name": "researcher", "children": []},
        {"name": "writer", "children": [
          {"name": "editor", "children": []}
        ]}
      ]
    }
  ],
  "total_spawns": 3
}
```

## Related

- [Gateway Chat](gateway-chat.md): chat triggers agent execution
- [Protocols](protocols.md): the feature protocol system

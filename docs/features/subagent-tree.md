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

1. When `praisonaiagents` is installed, the manager subscribes to its
   `subagent_stop` hook, so every subagent that finishes is recorded as
   `completed` or `failed` (with `error`). The child name is the hook's
   `agent_name`. A matching `running` record is closed; otherwise a new
   record is added under parent `main` (session defaults to `default`).
2. Your own code can record spawns with `register_spawn()` (status `running`)
   and end them with `complete(id, output)`, `fail(id, error)` or `cancel(id)`.
3. The tree for a session is built from its spawn records; an agent that is
   never a child is a root.

Records are kept in memory and cleared on restart. `summary(session_id=None)`
returns per-status counts; `running_count` in API responses is its `running`
value.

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

# Mark it done (or mgr.fail(spawn_id, "error") / mgr.cancel(spawn_id))
mgr.complete(spawn_id, output="done")

# Get the tree
tree = mgr.get_tree("my-session")
# {
#   "session_id": "my-session",
#   "roots": [{"name": "orchestrator", "children": [{"name": "researcher", ...}]}],
#   "total_spawns": 1,
#   "running_count": 0,
#   "summary": {...},
#   "subagents": [...]
# }
```

## REST API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/subagents` | GET | Spawn records plus `running_count` and `summary` (filter with `?session_id=` / `?status=`) |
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
  "total_spawns": 3,
  "running_count": 1
}
```

## Related

- [Gateway Chat](gateway-chat.md): chat triggers agent execution
- [Protocols](protocols.md): the feature protocol system

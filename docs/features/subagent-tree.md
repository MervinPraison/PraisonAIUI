# Subagent Tree View

> Visualize agent hierarchies — see which agents spawn subagents, track their status, and monitor the full execution tree.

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

Each sub-agent is a record in the server's `SubagentManager` with `id`,
`parent`, `child`, `agent`, `session_id`, `task`, `mode` (`background` or
`foreground`), `status` (`running`, then `completed`, `failed` or
`cancelled`), `output`, `error`, `message_count` and timestamps.

1. When `praisonaiagents` is installed, the manager subscribes to its
   `subagent_stop` hook, so every subagent that finishes is recorded as
   `completed` or `failed` (with `error`). The child name is the hook's
   `agent_name`. A matching `running` record is closed; otherwise a new
   record is added under parent `main` (session defaults to `default`).
2. `POST /api/subagents` spawns a sub-agent through the configured provider.
   It runs in the background by default, so the caller is not blocked
   (`"background": false` waits and returns the result).
3. `POST /api/subagents/item/{id}/messages` sends a follow-up to an existing
   sub-agent; the conversation is kept on the record (`messages`).
4. Your own code can record spawns with `register_spawn()` (status `running`)
   and end them with `complete(id, output)`, `fail(id, error)` or `cancel(id)`.
5. The tree for a session is built from its spawn records; an agent that is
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

# Move it on: complete(id, output), fail(id, error), cancel(id)
mgr.complete(spawn_id, "found 3 sources")
mgr.summary("my-session")
# {"running": 0, "completed": 1, "failed": 0, "cancelled": 0, "total": 1}

# Get the tree
tree = mgr.get_tree("my-session")
# {
#   "session_id": "my-session",
#   "roots": [{"name": "orchestrator", "children": [{"name": "researcher", ...}]}],
#   "total_spawns": 1, "running_count": 0, "summary": {...}, "subagents": [...]
# }
```

## REST API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/subagents` | GET | All records (`spawns`/`subagents`, `running_count`, `summary`, `default_mode`); filter with `?session_id=` and `?status=` |
| `/api/subagents` | POST | Spawn a sub-agent (`{"task", "session_id"?, "parent_agent"?, "child_agent"?, "background"?: true}`); 202 while running in the background, 200 with the result in the foreground |
| `/api/subagents/{session_id}` | GET | Tree for a session, plus `subagents`, `running_count` and `summary` |
| `/api/subagents/item/{subagent_id}` | GET | One record, including `messages` |
| `/api/subagents/item/{subagent_id}/messages` | POST | Follow-up message (`{"content", "sender"?, "run"?: true, "background"?}`) |
| `/api/subagents/item/{subagent_id}/cancel` | POST | Cancel a running sub-agent |

The same operations are available from the terminal (`aiui subagents
list|spawn|get|send|cancel`) and to external agents through `aiui mcp serve`
(`aiui_list_subagents`, `aiui_spawn_subagent`, `aiui_get_subagent`,
`aiui_send_subagent_message`, `aiui_cancel_subagent`).

### Spawn

```bash
curl -X POST http://localhost:8000/api/subagents \
  -H 'Content-Type: application/json' \
  -d '{"task": "Summarise the open PRs", "child_agent": "reviewer", "session_id": "my-session"}'
```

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
  "running_count": 1,
  "summary": {"running": 1, "completed": 2, "failed": 0, "cancelled": 0, "total": 3},
  "subagents": [...]
}
```

## Related

- [Gateway Chat](https://ui.praison.ai/docs/features/gateway-chat.md): chat triggers agent execution
- [Protocols](https://ui.praison.ai/docs/features/protocols.md): the feature protocol system

## Related pages

- [Code Execution](https://ui.praison.ai/docs/features/code-execution.md)
- [Tree View](https://ui.praison.ai/docs/components/tree-view.md)
- [Schedules, Background Jobs & Kanban Boards](https://ui.praison.ai/docs/features/schedules-and-jobs.md)

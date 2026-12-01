"""Protocol-driven Turn Queue & Live Steering for PraisonAIUI sessions.

Gives every PraisonAIUI host and plugin a modular, swappable contract for the
two mid-flight message behaviors (Cursor / Codex parity):

1. **Steer** (``busy_mode="steer"``) — inject live guidance into an active run
   (wiring directly into ``praisonaiagents.Agent.steer`` when registered).
2. **Queue** (``busy_mode="queue"``) — enqueue follow-up prompts/tasks so they
   wait for the current turn to complete and run FIFO, with remove & promote-to-steer.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Literal, Optional, Protocol, runtime_checkable

BusyDeliveryMode = Literal["steer", "queue"]
SteerCallback = Callable[[str, str], Any]


@dataclass
class QueuedMessage:
    """A single follow-up message/task waiting in a session's FIFO queue."""

    id: str
    session_id: str
    content: str
    sender: str = "user"
    created_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@runtime_checkable
class TurnQueueProtocol(Protocol):
    """Protocol for swappable session queue & live-steering backends."""

    def get_busy_mode(self, session_id: str) -> BusyDeliveryMode: ...
    def set_busy_mode(self, session_id: str, mode: str) -> BusyDeliveryMode: ...
    def enqueue(
        self,
        session_id: str,
        content: str,
        *,
        sender: str = "user",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> QueuedMessage: ...
    def list_queue(self, session_id: str) -> List[QueuedMessage]: ...
    def dequeue(self, session_id: str) -> Optional[QueuedMessage]: ...
    def remove(self, session_id: str, item_id: str) -> bool: ...
    def clear(self, session_id: str) -> int: ...
    def register_steer_hook(self, session_id: str, callback: SteerCallback) -> None: ...
    def unregister_steer_hook(self, session_id: str) -> None: ...
    def steer(self, session_id: str, content: str, *, sender: str = "user") -> Dict[str, Any]: ...
    def drain_steering(self, session_id: str) -> List[Dict[str, Any]]: ...
    def promote_to_steer(self, session_id: str, item_id: str) -> Optional[Dict[str, Any]]: ...


class InMemoryTurnQueue:
    """Default zero-dependency in-memory implementation of ``TurnQueueProtocol``."""

    def __init__(self, *, default_mode: BusyDeliveryMode = "queue") -> None:
        if default_mode not in ("steer", "queue"):
            raise ValueError("default_mode must be 'steer' or 'queue'")
        self.default_mode: BusyDeliveryMode = default_mode
        self._modes: Dict[str, BusyDeliveryMode] = {}
        self._queues: Dict[str, List[QueuedMessage]] = {}
        self._steer_hooks: Dict[str, SteerCallback] = {}
        self._pending_steering: Dict[str, List[Dict[str, Any]]] = {}

    def get_busy_mode(self, session_id: str) -> BusyDeliveryMode:
        return self._modes.get(session_id, self.default_mode)

    def set_busy_mode(self, session_id: str, mode: str) -> BusyDeliveryMode:
        clean = (mode or "").strip().lower()
        if clean not in ("steer", "queue"):
            raise ValueError(f"Unsupported busy_mode {mode!r}; expected 'steer' or 'queue'")
        self._modes[session_id] = clean  # type: ignore[assignment]
        return clean  # type: ignore[return-value]

    def enqueue(
        self,
        session_id: str,
        content: str,
        *,
        sender: str = "user",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> QueuedMessage:
        clean = (content or "").strip()
        if not clean:
            raise ValueError("Queued message content must not be empty")
        item = QueuedMessage(
            id=f"q_{uuid.uuid4().hex[:8]}",
            session_id=session_id,
            content=clean,
            sender=(sender or "user").strip() or "user",
            metadata=dict(metadata or {}),
        )
        self._queues.setdefault(session_id, []).append(item)
        return item

    def list_queue(self, session_id: str) -> List[QueuedMessage]:
        return list(self._queues.get(session_id, ()))

    def dequeue(self, session_id: str) -> Optional[QueuedMessage]:
        items = self._queues.get(session_id)
        if not items:
            return None
        return items.pop(0)

    def remove(self, session_id: str, item_id: str) -> bool:
        items = self._queues.get(session_id)
        if not items:
            return False
        for idx, item in enumerate(items):
            if item.id == item_id:
                items.pop(idx)
                return True
        return False

    def clear(self, session_id: str) -> int:
        items = self._queues.pop(session_id, [])
        return len(items)

    def register_steer_hook(self, session_id: str, callback: SteerCallback) -> None:
        self._steer_hooks[session_id] = callback

    def unregister_steer_hook(self, session_id: str) -> None:
        self._steer_hooks.pop(session_id, None)

    def steer(self, session_id: str, content: str, *, sender: str = "user") -> Dict[str, Any]:
        clean = (content or "").strip()
        if not clean:
            raise ValueError("Steering instruction must not be empty")
        hook = self._steer_hooks.get(session_id)
        injected_live = False
        if hook is not None:
            try:
                hook(clean, sender)
                injected_live = True
            except Exception:  # noqa: BLE001 - a broken hook falls back to the next turn
                injected_live = False
        entry = {
            "id": f"st_{uuid.uuid4().hex[:8]}",
            "session_id": session_id,
            "content": clean,
            "sender": (sender or "user").strip() or "user",
            "injected_live": injected_live,
            "timestamp": time.time(),
        }
        if not injected_live:
            self._pending_steering.setdefault(session_id, []).append(entry)
        return entry

    def drain_steering(self, session_id: str) -> List[Dict[str, Any]]:
        """Pop steering not delivered live; the next turn prepends it."""
        return self._pending_steering.pop(session_id, [])

    def promote_to_steer(self, session_id: str, item_id: str) -> Optional[Dict[str, Any]]:
        items = self._queues.get(session_id)
        if not items:
            return None
        for idx, item in enumerate(items):
            if item.id == item_id:
                removed = items.pop(idx)
                res = self.steer(session_id, removed.content, sender=removed.sender)
                res["promoted_from"] = removed.id
                return res
        return None


_turn_queue: Optional[TurnQueueProtocol] = None


def get_turn_queue() -> TurnQueueProtocol:
    global _turn_queue
    if _turn_queue is None:
        _turn_queue = InMemoryTurnQueue()
    return _turn_queue


def set_turn_queue(queue: Optional[TurnQueueProtocol]) -> None:
    """Swap the active ``TurnQueueProtocol`` implementation (or reset with ``None``)."""
    global _turn_queue
    _turn_queue = queue


__all__ = [
    "BusyDeliveryMode",
    "InMemoryTurnQueue",
    "QueuedMessage",
    "SteerCallback",
    "TurnQueueProtocol",
    "get_turn_queue",
    "set_turn_queue",
]

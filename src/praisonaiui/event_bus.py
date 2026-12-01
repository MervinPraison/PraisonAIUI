"""Protocol-driven replayable Event Bus + Starlette WebSocket stream helpers.

Provides a zero-dependency, sequence-numbered pub/sub contract for real-time
PraisonAIUI plugins and hosts (aligned with ``praisonaiagents.bus.EventBus``):

- Per-topic ring-buffered history with ``after_seq`` replay on reconnect.
- Global fan-out stream for cross-topic notifications/inboxes.
- Non-blocking queue backpressure (oldest unread frame evicted, never stalls).
- One-line Starlette ``WebSocketRoute`` builders (``ws_event_route`` / ``ws_global_route``).
"""

from __future__ import annotations

import asyncio
import itertools
from collections import deque
from datetime import datetime, timezone
from typing import (
    Any,
    AsyncIterator,
    Callable,
    Dict,
    List,
    Optional,
    Protocol,
    Set,
    runtime_checkable,
)

from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect


@runtime_checkable
class EventBusProtocol(Protocol):
    """Protocol for swappable replayable event buses (in-memory, Redis, NATS)."""

    def publish(
        self,
        topic: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]: ...

    def history(self, topic: str, *, after_seq: int = 0) -> List[Dict[str, Any]]: ...

    def subscribe(self, topic: str) -> "asyncio.Queue[Dict[str, Any]]": ...

    def unsubscribe(self, topic: str, queue: "asyncio.Queue[Dict[str, Any]]") -> None: ...

    def subscribe_global(self) -> "asyncio.Queue[Dict[str, Any]]": ...

    def unsubscribe_global(self, queue: "asyncio.Queue[Dict[str, Any]]") -> None: ...


class InMemoryEventBus:
    """Default zero-dependency ``EventBusProtocol`` with per-topic ring buffers.

    ``publish`` must run on the event loop thread that owns the subscriber queues
    (``asyncio.Queue`` is not thread-safe); from worker threads use
    ``loop.call_soon_threadsafe(bus.publish, ...)``.
    """

    def __init__(
        self,
        *,
        max_history: int = 500,
        queue_size: int = 256,
        topic_key: str = "topic",
    ) -> None:
        self._seq = itertools.count(1)
        self._max_history = max(1, int(max_history))
        self._queue_size = max(1, int(queue_size))
        self._topic_key = topic_key
        self._history: Dict[str, deque[Dict[str, Any]]] = {}
        self._topic_subs: Dict[str, Set[asyncio.Queue[Dict[str, Any]]]] = {}
        self._global_subs: Set[asyncio.Queue[Dict[str, Any]]] = set()
        self._sinks: List[Callable[[Dict[str, Any]], Any]] = []

    def add_sink(self, callback: Callable[[Dict[str, Any]], Any]) -> Callable[[], None]:
        """Register a read-only observer (mirrors ``praisonaiagents.bus.EventBus``)."""
        self._sinks.append(callback)

        def _remove() -> None:
            if callback in self._sinks:
                self._sinks.remove(callback)

        return _remove

    def publish(
        self,
        topic: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        event: Dict[str, Any] = {
            "seq": next(self._seq),
            self._topic_key: topic,
            "type": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "payload": dict(payload) if payload else {},
        }
        buf = self._history.setdefault(topic, deque(maxlen=self._max_history))
        buf.append(event)

        for q in list(self._topic_subs.get(topic, ())):
            self._offer(q, event)
        for q in list(self._global_subs):
            self._offer(q, event)
        for sink in list(self._sinks):
            try:
                sink(event)
            except Exception:  # noqa: BLE001
                pass
        return event

    @staticmethod
    def _offer(q: "asyncio.Queue[Dict[str, Any]]", event: Dict[str, Any]) -> None:
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            try:
                q.get_nowait()
                q.put_nowait(event)
            except asyncio.QueueEmpty:
                pass

    def history(self, topic: str, *, after_seq: int = 0) -> List[Dict[str, Any]]:
        buf = self._history.get(topic)
        if not buf:
            return []
        return [ev for ev in buf if int(ev.get("seq", 0)) > after_seq]

    def clear_topic(self, topic: str) -> None:
        self._history.pop(topic, None)

    def subscribe(self, topic: str) -> "asyncio.Queue[Dict[str, Any]]":
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=self._queue_size)
        self._topic_subs.setdefault(topic, set()).add(q)
        return q

    def unsubscribe(self, topic: str, queue: "asyncio.Queue[Dict[str, Any]]") -> None:
        subs = self._topic_subs.get(topic)
        if subs:
            subs.discard(queue)
            if not subs:
                del self._topic_subs[topic]

    def subscribe_global(self) -> "asyncio.Queue[Dict[str, Any]]":
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=self._queue_size)
        self._global_subs.add(q)
        return q

    def unsubscribe_global(self, queue: "asyncio.Queue[Dict[str, Any]]") -> None:
        self._global_subs.discard(queue)


async def _live(ws: WebSocket, q: "asyncio.Queue[Dict[str, Any]]") -> AsyncIterator[Dict[str, Any]]:
    """Yield queued events until the client disconnects (even on a quiet topic)."""

    async def _until_disconnect() -> None:
        while (await ws.receive())["type"] != "websocket.disconnect":
            pass

    watcher = asyncio.ensure_future(_until_disconnect())
    try:
        while True:
            getter = asyncio.ensure_future(q.get())
            await asyncio.wait({getter, watcher}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():
                getter.cancel()
                return
            yield getter.result()
    finally:
        watcher.cancel()


def ws_event_route(
    bus: EventBusProtocol,
    path: str = "/ws/{topic}",
    *,
    topic_param: str = "topic",
) -> WebSocketRoute:
    """Create a Starlette ``WebSocketRoute`` that replays ``?after_seq=`` then streams live."""

    async def _endpoint(ws: WebSocket) -> None:
        topic = str(ws.path_params.get(topic_param, ""))
        try:
            after_seq = int(ws.query_params.get("after_seq", "0"))
        except ValueError:
            after_seq = 0
        await ws.accept()
        q = bus.subscribe(topic)
        try:
            last_sent = after_seq
            for ev in bus.history(topic, after_seq=after_seq):
                await ws.send_json(ev)
                last_sent = max(last_sent, int(ev.get("seq", 0)))
            async for ev in _live(ws, q):
                if int(ev.get("seq", 0)) <= last_sent:
                    continue
                last_sent = int(ev.get("seq", 0))
                await ws.send_json(ev)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            bus.unsubscribe(topic, q)

    return WebSocketRoute(path, _endpoint)


def ws_global_route(bus: EventBusProtocol, path: str = "/ws/events") -> WebSocketRoute:
    """Create a Starlette ``WebSocketRoute`` streaming all global bus events."""

    async def _endpoint(ws: WebSocket) -> None:
        await ws.accept()
        q = bus.subscribe_global()
        try:
            async for ev in _live(ws, q):
                await ws.send_json(ev)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            bus.unsubscribe_global(q)

    return WebSocketRoute(path, _endpoint)


__all__ = [
    "EventBusProtocol",
    "InMemoryEventBus",
    "ws_event_route",
    "ws_global_route",
]

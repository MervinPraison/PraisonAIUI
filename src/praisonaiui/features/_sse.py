"""Shared graceful-shutdown coordination for Server-Sent Events (SSE) streams.

Uvicorn waits for active HTTP response tasks to finish *before* entering ASGI
lifespan shutdown (and defaults ``timeout_graceful_shutdown`` to ``None``).
Long-lived SSE generators that block on ``queue.get()`` or ``asyncio.sleep()``
therefore stall ``SIGTERM`` / ``SIGINT`` indefinitely unless they wake up as
soon as the exit signal arrives.

This module provides:

* A loop-safe shutdown event registry (``WeakKeyDictionary`` keyed by running
  event loop) so concurrent loops and ``TestClient`` runs never leak state.
* ``install_shutdown_signal_bridge()`` / ``uninstall_shutdown_signal_bridge()``,
  called from ``features.lifecycle`` during lifespan startup/shutdown. On the
  main thread it chains existing ``SIGINT`` / ``SIGTERM`` (and ``SIGBREAK`` on
  Windows) handlers so every active SSE loop wakes immediately while Uvicorn's
  own ``handle_exit`` still runs unchanged (preserving double-SIGINT force exit).
* ``wait_or_shutdown()`` and ``sleep_or_shutdown()`` helpers used by all SSE
  endpoints so streams exit promptly on either server shutdown or client
  disconnect.
"""

from __future__ import annotations

import asyncio
import signal
import threading
from typing import Any, Awaitable
from weakref import WeakKeyDictionary


class _Sentinel:
    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


#: Returned when the server is shutting down and the SSE generator should exit.
SHUTDOWN = _Sentinel("SHUTDOWN")
#: Returned when the client disconnected and the SSE generator should exit.
DISCONNECTED = _Sentinel("DISCONNECTED")
#: Returned when the wait timed out (time to emit a keepalive/ping frame).
TIMEOUT = _Sentinel("TIMEOUT")

_state_lock = threading.Lock()
_shutting_down = False
_loop_events: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Event] = WeakKeyDictionary()
# Maps signal number -> (previous_handler, installed_wrapper)
_installed_signals: dict[int, tuple[Any, Any]] = {}


def _handled_signals() -> tuple[int, ...]:
    sigs = [signal.SIGINT]
    if hasattr(signal, "SIGTERM"):
        sigs.append(signal.SIGTERM)
    if hasattr(signal, "SIGBREAK"):
        sigs.append(signal.SIGBREAK)
    return tuple(sigs)


def is_shutting_down() -> bool:
    """Return True once shutdown has been signaled."""
    return _shutting_down


def get_shutdown_event() -> asyncio.Event:
    """Return the shutdown ``asyncio.Event`` bound to the current running loop."""
    loop = asyncio.get_running_loop()
    with _state_lock:
        ev = _loop_events.get(loop)
        if ev is None:
            ev = asyncio.Event()
            _loop_events[loop] = ev
        if _shutting_down:
            ev.set()
        return ev


def signal_shutdown() -> None:
    """Mark the process as shutting down and wake all waiting SSE loops."""
    global _shutting_down
    with _state_lock:
        _shutting_down = True
        items = list(_loop_events.items())
    for loop, ev in items:
        if loop.is_closed():
            continue
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass


def reset_shutdown_state() -> None:
    """Reset shutdown state for a fresh server lifespan or test run."""
    global _shutting_down
    with _state_lock:
        _shutting_down = False
        _loop_events.clear()


def install_shutdown_signal_bridge() -> None:
    """Chain OS termination signals on the main thread to wake SSE streams.

    Safe to call from worker threads (e.g. Starlette ``TestClient``), where it
    is a no-op for OS signals while still resetting the shutdown flag for the
    new lifespan.
    """
    reset_shutdown_state()
    if threading.current_thread() is not threading.main_thread():
        return
    with _state_lock:
        for sig in _handled_signals():
            if sig in _installed_signals:
                continue
            try:
                prev = signal.getsignal(sig)
            except (ValueError, OSError):
                continue

            def _make_handler(previous: Any, signum_expected: int):
                def _handler(signum: int, frame: Any) -> None:
                    signal_shutdown()
                    if callable(previous):
                        previous(signum, frame)
                    elif previous == signal.SIG_IGN:
                        return
                    elif previous == signal.SIG_DFL:
                        if signum_expected == signal.SIGINT:
                            raise KeyboardInterrupt
                        signal.signal(signum, signal.SIG_DFL)
                        signal.raise_signal(signum)

                return _handler

            wrapper = _make_handler(prev, sig)
            try:
                signal.signal(sig, wrapper)
                _installed_signals[sig] = (prev, wrapper)
            except (ValueError, OSError):
                continue


def uninstall_shutdown_signal_bridge() -> None:
    """Restore original signal handlers if our wrappers are still active."""
    if threading.current_thread() is not threading.main_thread():
        return
    with _state_lock:
        entries = list(_installed_signals.items())
        _installed_signals.clear()
    for sig, (prev, wrapper) in entries:
        try:
            if signal.getsignal(sig) is wrapper:
                signal.signal(sig, prev)
        except (ValueError, OSError):
            continue


async def _is_disconnected(request: Any) -> bool:
    if request is None:
        return False
    checker = getattr(request, "is_disconnected", None)
    if checker is None:
        return False
    try:
        return bool(await checker())
    except Exception:
        return False


def _close_unawaited(awaitable: Any) -> None:
    if asyncio.iscoroutine(awaitable):
        awaitable.close()


async def wait_or_shutdown(
    awaitable: Awaitable[Any],
    request: Any = None,
    *,
    timeout: float,
) -> Any:
    """Await ``awaitable`` up to ``timeout`` seconds, waking early on shutdown.

    Returns the resolved value of ``awaitable``, or one of the module sentinels:
    ``SHUTDOWN``, ``DISCONNECTED``, or ``TIMEOUT``.
    """
    if _shutting_down:
        _close_unawaited(awaitable)
        return SHUTDOWN
    if await _is_disconnected(request):
        _close_unawaited(awaitable)
        return DISCONNECTED

    shutdown_event = get_shutdown_event()
    if shutdown_event.is_set():
        _close_unawaited(awaitable)
        return SHUTDOWN

    item_task: asyncio.Task[Any] = asyncio.ensure_future(awaitable)
    stop_task: asyncio.Task[Any] = asyncio.create_task(shutdown_event.wait())
    done: set[asyncio.Task[Any]] = set()
    pending: set[asyncio.Task[Any]] = {item_task, stop_task}
    try:
        done, pending = await asyncio.wait(
            {item_task, stop_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    if stop_task in done or _shutting_down:
        # Consume any exception if item_task finished in the same tick.
        if item_task in done and not item_task.cancelled():
            item_task.exception()
        return SHUTDOWN
    if item_task in done:
        return item_task.result()
    if await _is_disconnected(request):
        return DISCONNECTED
    return TIMEOUT


async def sleep_or_shutdown(delay: float, request: Any = None) -> bool:
    """Sleep up to ``delay`` seconds, returning False on shutdown or disconnect."""
    if _shutting_down or await _is_disconnected(request):
        return False
    shutdown_event = get_shutdown_event()
    if shutdown_event.is_set():
        return False
    try:
        await asyncio.wait_for(shutdown_event.wait(), timeout=delay)
        return False
    except asyncio.TimeoutError:
        if _shutting_down or await _is_disconnected(request):
            return False
        return True


__all__ = [
    "DISCONNECTED",
    "SHUTDOWN",
    "TIMEOUT",
    "get_shutdown_event",
    "install_shutdown_signal_bridge",
    "is_shutting_down",
    "reset_shutdown_state",
    "signal_shutdown",
    "sleep_or_shutdown",
    "uninstall_shutdown_signal_bridge",
    "wait_or_shutdown",
]

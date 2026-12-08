"""Tests for graceful SSE shutdown coordination (features._sse and SSE streams)."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

from praisonaiui.features import _sse


class _FakeRequest:
    def __init__(self, disconnected: bool = False, query_params: dict | None = None, path_params: dict | None = None):
        self._disconnected = disconnected
        self.query_params = query_params or {}
        self.path_params = path_params or {}

    async def is_disconnected(self) -> bool:
        return self._disconnected


@pytest.fixture(autouse=True)
def _clean_sse_state():
    _sse.reset_shutdown_state()
    yield
    _sse.uninstall_shutdown_signal_bridge()
    _sse.reset_shutdown_state()


@pytest.mark.asyncio
async def test_wait_or_shutdown_returns_item_and_timeout():
    q: asyncio.Queue[str] = asyncio.Queue()
    await q.put("hello")
    res = await _sse.wait_or_shutdown(q.get(), _FakeRequest(), timeout=5.0)
    assert res == "hello"

    res_timeout = await _sse.wait_or_shutdown(q.get(), _FakeRequest(), timeout=0.02)
    assert res_timeout is _sse.TIMEOUT


@pytest.mark.asyncio
async def test_wait_or_shutdown_wakes_immediately_on_signal_shutdown():
    q: asyncio.Queue[str] = asyncio.Queue()

    async def trigger():
        await asyncio.sleep(0.03)
        _sse.signal_shutdown()

    t0 = time.monotonic()
    task = asyncio.create_task(trigger())
    res = await _sse.wait_or_shutdown(q.get(), _FakeRequest(), timeout=30.0)
    await task
    elapsed = time.monotonic() - t0

    assert res is _sse.SHUTDOWN
    assert elapsed < 1.0


@pytest.mark.asyncio
async def test_wait_or_shutdown_respects_client_disconnect():
    q: asyncio.Queue[str] = asyncio.Queue()
    res = await _sse.wait_or_shutdown(q.get(), _FakeRequest(disconnected=True), timeout=30.0)
    assert res is _sse.DISCONNECTED


@pytest.mark.asyncio
async def test_sleep_or_shutdown_wakes_early_and_handles_disconnect():
    assert await _sse.sleep_or_shutdown(0.01, _FakeRequest()) is True
    assert await _sse.sleep_or_shutdown(10.0, _FakeRequest(disconnected=True)) is False

    async def trigger():
        await asyncio.sleep(0.03)
        _sse.signal_shutdown()

    t0 = time.monotonic()
    task = asyncio.create_task(trigger())
    cont = await _sse.sleep_or_shutdown(30.0, _FakeRequest())
    await task
    assert cont is False
    assert (time.monotonic() - t0) < 1.0


def test_signal_bridge_chains_and_restores_handler():
    if not hasattr(signal, "SIGTERM"):
        pytest.skip("SIGTERM not available on this platform")

    called: list[int] = []
    orig = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, lambda signum, frame: called.append(signum))
        _sse.install_shutdown_signal_bridge()
        wrapped = signal.getsignal(signal.SIGTERM)
        assert callable(wrapped)

        # Invoke the chained handler directly to verify both shutdown wakeup and chaining.
        wrapped(signal.SIGTERM, None)
        assert _sse.is_shutting_down() is True
        assert called == [signal.SIGTERM]

        _sse.uninstall_shutdown_signal_bridge()
        assert signal.getsignal(signal.SIGTERM) is not wrapped
    finally:
        signal.signal(signal.SIGTERM, orig)


def test_signal_bridge_is_safe_on_worker_thread():
    errors: list[Exception] = []

    def worker():
        try:
            _sse.install_shutdown_signal_bridge()
            _sse.uninstall_shutdown_signal_bridge()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=5.0)
    assert not errors


@pytest.mark.asyncio
async def test_all_five_sse_generators_exit_cleanly_on_shutdown():
    from praisonaiui.features import approvals as approvals_mod
    from praisonaiui.features import jobs as jobs_mod
    from praisonaiui.features import kanban as kanban_mod
    from praisonaiui.features import notifications as notif_mod
    from praisonaiui.features import window_message as win_mod

    notif_feat = notif_mod.NotificationsFeature()
    approvals_feat = approvals_mod.ApprovalsFeature()
    kanban_feat = kanban_mod.KanbanFeature()
    jobs_feat = jobs_mod.JobsFeature()
    win_feat = win_mod.WindowMessageFeature()

    store = jobs_mod.get_job_store()
    job_id = "sse-shutdown-test-job"
    await jobs_mod._store_save(
        store,
        {
            "id": job_id,
            "job_id": job_id,
            "status": jobs_mod.JobStatus.RUNNING.value,
            "prompt": "sse shutdown test",
            "progress_percentage": 10,
            "progress_step": "working",
        },
    )

    async def drain_until_shutdown(resp):
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
        return chunks

    try:
        resp_n = await notif_feat._stream(_FakeRequest())
        resp_a = await approvals_feat._stream(_FakeRequest())
        resp_k = await kanban_feat._events(_FakeRequest())
        resp_j = await jobs_feat._stream(_FakeRequest(path_params={"job_id": job_id}))
        resp_w = await win_feat._sse_stream(_FakeRequest())

        tasks = [
            asyncio.create_task(drain_until_shutdown(r))
            for r in (resp_n, resp_a, resp_k, resp_j, resp_w)
        ]
        await asyncio.sleep(0.05)
        _sse.signal_shutdown()

        results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=2.0)
        assert len(results) == 5
        # First frames yielded before exit
        assert any("ready" in str(c) for c in results[0])
        assert any("connected" in str(c) for c in results[1])
        assert any("keepalive" in str(c) for c in results[2])
        assert any("status" in str(c) for c in results[3])
    finally:
        await jobs_mod._store_delete(store, job_id)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_uvicorn_sigterm_exits_promptly_with_open_sse_streams(tmp_path):
    """End-to-end repro of PRAISONAIUI-HANDOFF Finding 2 under raw uvicorn."""
    if not hasattr(signal, "SIGTERM"):
        pytest.skip("SIGTERM not available on this platform")

    port = _free_port()
    marker = tmp_path / "shutdown_ran.txt"
    script = tmp_path / "app_probe.py"
    script.write_text(
        f"""
from pathlib import Path
import uvicorn
import praisonaiui as aiui
from praisonaiui.server import create_app

@aiui.on_app_shutdown
async def _mark_shutdown():
    Path({str(marker)!r}).write_text("ok", encoding="utf-8")

app = create_app()
if __name__ == "__main__":
    # Deliberately omit timeout_graceful_shutdown (default None), matching raw uvicorn.
    uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
""",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["AIUI_DATA_DIR"] = str(tmp_path / "data")
    env["AIUI_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(script)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    conns = []
    try:
        # Wait for server readiness
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.0) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError("uvicorn server did not become ready in time")

        # Hold BOTH notifications and approvals SSE streams open simultaneously
        for path in ("/api/notifications/stream", "/api/approvals/stream"):
            resp = urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5.0)
            first_line = resp.readline()
            assert first_line, f"expected initial SSE frame from {path}"
            conns.append(resp)

        # Send SIGTERM while both SSE clients stay connected
        t0 = time.monotonic()
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            pytest.fail("uvicorn stalled >3.0s on SIGTERM with open SSE streams")
        elapsed = time.monotonic() - t0

        assert elapsed < 2.5, f"graceful shutdown took too long: {elapsed:.2f}s"
        assert marker.exists() and marker.read_text(encoding="utf-8") == "ok", (
            "lifespan shutdown hooks did not run on graceful SIGTERM"
        )
    finally:
        for c in conns:
            try:
                c.close()
            except Exception:
                pass
        if proc.poll() is None:
            proc.kill()
            proc.wait()

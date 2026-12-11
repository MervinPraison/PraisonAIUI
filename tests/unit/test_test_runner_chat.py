"""``aiui test chat`` waits for the reply instead of reading history too early (#763)."""

from __future__ import annotations

import pytest
import typer

from praisonaiui import test_runner as tr


class _Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


def _fake_server(monkeypatch, delay: float, reply=lambda text: "Hi TestAlice"):
    """Each reply lands in history *delay* seconds after its send."""
    clock = _Clock()
    monkeypatch.setattr(tr.time, "time", clock.time)
    monkeypatch.setattr(tr.time, "sleep", clock.sleep)
    monkeypatch.setattr(tr, "_check_server", lambda s: True)
    sends: dict[str, list] = {}

    def fake_post(server, path, body=None):
        sends.setdefault(body["session_id"], []).append((clock.now, body["message"]))
        return {"status": "sent", "session_id": body["session_id"]}

    def fake_get(server, path):
        sid = path.rsplit("/", 1)[1]
        msgs = []
        for at, text in sends.get(sid, []):
            msgs.append({"role": "user", "content": text})
            if clock.now >= at + delay:
                msgs.append({"role": "assistant", "content": reply(text)})
        return {"messages": msgs}

    monkeypatch.setattr(tr, "_post", fake_post)
    monkeypatch.setattr(tr, "_get", fake_get)


def test_slow_live_reply_passes(monkeypatch):
    # 45 s exceeded the old 20 s poll: Step 1 saw only the user message.
    _fake_server(monkeypatch, delay=45)
    tr.test_chat(server="http://x")  # no typer.Exit


def test_waits_for_second_reply_in_same_session(monkeypatch):
    _fake_server(monkeypatch, delay=30)
    sid = "s1"
    tr._post("http://x", "/api/chat/send", {"session_id": sid, "message": "a"})
    tr._wait_for_response("http://x", sid)
    tr._post("http://x", "/api/chat/send", {"session_id": sid, "message": "b"})
    msgs = tr._wait_for_response("http://x", sid, replies=2)
    assert sum(m["role"] == "assistant" for m in msgs) == 2


def test_memory_check_ignores_first_reply(monkeypatch):
    # The first reply echoes the name; a forgetful follow-up must still fail.
    _fake_server(
        monkeypatch, delay=1, reply=lambda t: "I don't know" if "?" in t else "Hi TestAlice"
    )
    with pytest.raises(typer.Exit):
        tr.test_chat(server="http://x")

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from calli_bridge.commands import CallCommands, CallNotifier, parse_command
from calli_bridge.control import CalliControl, CallInfo


class FakePhoned:
    """A minimal phoned speaking protocol v1 on a Unix socket."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.call: dict | None = None
        self.requests: list[dict] = []
        self.watchers: list[asyncio.StreamWriter] = []
        self.seq = 0
        self._server: asyncio.AbstractServer | None = None

    async def __aenter__(self) -> FakePhoned:  # noqa: PYI034
        self._server = await asyncio.start_unix_server(self._handle, str(self.path))
        return self

    async def __aexit__(self, *exc) -> None:
        assert self._server is not None
        self._server.close()
        for writer in self.watchers:
            writer.close()

    async def emit(self, event: str, call: dict) -> None:
        self.seq += 1
        line = json.dumps({"seq": self.seq, "event": event, "data": call}) + "\n"
        for writer in self.watchers:
            writer.write(line.encode())
            await writer.drain()

    async def _handle(self, reader, writer) -> None:
        while line := await reader.readline():
            request = json.loads(line)
            self.requests.append(request)
            reply = self._reply(request)
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
            if request["cmd"] == "watch":
                self.watchers.append(writer)
                return

    def _reply(self, request: dict) -> dict:
        cmd = request["cmd"]
        ok = {"id": request["id"], "ok": True}
        if cmd == "status":
            return {**ok, "data": {"backend": "mock", "call": self.call}}
        if cmd == "watch":
            return {**ok, "data": {}}
        if cmd == "dial":
            self.call = _call(request["number"], "outgoing", "dialing")
            return {**ok, "data": {"call": self.call}}
        if cmd in ("answer", "hangup"):
            if self.call is None:
                return {
                    "id": request["id"],
                    "ok": False,
                    "error": {"code": "no_call", "message": "no call", "hint": None},
                }
            state = "active" if cmd == "answer" else "ended"
            self.call = {**self.call, "state": state}
            call, self.call = self.call, (None if cmd == "hangup" else self.call)
            return {**ok, "data": {"call": call}}
        raise AssertionError(cmd)


def _call(number: str, direction: str, state: str) -> dict:
    return {
        "id": "call-1",
        "number": number,
        "direction": direction,
        "state": state,
        "started_at": 0,
    }


@pytest.fixture
def socket_path(tmp_path: Path) -> Path:
    return tmp_path / "phoned.sock"


def test_parse_command_forms() -> None:
    assert parse_command("/call +81 90-1234-5678") == ("call", "+81 90-1234-5678")
    assert parse_command("/dial 117") == ("call", "117")
    assert parse_command("/answer@CalliBot") == ("answer", "")
    assert parse_command("  /HANGUP ") == ("hangup", "")
    assert parse_command("/unknown") is None
    assert parse_command("hello /call 1") is None


async def test_no_reply_looks_like_a_command(socket_path: Path) -> None:
    """Telegram treats the account's own messages as commands."""
    commands = CallCommands(CalliControl(socket_path))
    for name, argument in [("help", ""), ("call", ""), ("call", "x;y"), ("status", "")]:
        assert parse_command(await commands.execute(name, argument)) is None


async def test_dial_answer_hangup_status(socket_path: Path) -> None:
    async with FakePhoned(socket_path) as phoned:
        commands = CallCommands(CalliControl(socket_path))

        reply = await commands.execute("call", "+819012345678")
        assert "Dialing." in reply
        assert phoned.requests[-1] == {
            "id": 1,
            "cmd": "dial",
            "number": "+819012345678",
        }

        assert "No call." not in await commands.execute("status")
        assert "Hung up" in await commands.execute("hangup")
        assert "No call." in await commands.execute("status")
        # Errors from phoned are reported, not raised.
        assert "no_call" in await commands.execute("answer")


async def test_invalid_number_is_rejected_locally(socket_path: Path) -> None:
    async with FakePhoned(socket_path) as phoned:
        commands = CallCommands(CalliControl(socket_path))
        assert "Usage:" in await commands.execute("call", "")
        assert "may contain" in await commands.execute("call", "+81; rm -rf /")
        assert phoned.requests == []


async def test_reject_only_hangs_up_a_ringing_incoming_call(socket_path: Path) -> None:
    async with FakePhoned(socket_path) as phoned:
        commands = CallCommands(CalliControl(socket_path))
        assert "No incoming call" in await commands.execute("reject")

        phoned.call = _call("+8150", "outgoing", "active")
        assert "/hangup" in await commands.execute("reject")
        assert phoned.call is not None

        phoned.call = _call("+8150", "incoming", "ringing")
        assert "Rejected" in await commands.execute("reject")
        assert phoned.call is None


async def test_daemon_down_is_a_readable_error(socket_path: Path) -> None:
    commands = CallCommands(CalliControl(socket_path))
    reply = await commands.execute("status")
    assert "daemon_unavailable" in reply
    assert "phoned" in reply


async def test_notifier_announces_incoming_and_end(socket_path: Path) -> None:
    async with FakePhoned(socket_path) as phoned:
        posted: asyncio.Queue[str] = asyncio.Queue()
        notifier = CallNotifier(CalliControl(socket_path))
        task = asyncio.create_task(notifier.run(posted.put))
        try:
            for _ in range(100):
                if phoned.watchers:
                    break
                await asyncio.sleep(0.01)
            ringing = _call("+819011112222", "incoming", "ringing")
            await phoned.emit("call_updated", ringing)
            await phoned.emit("call_updated", ringing)  # duplicate: no new post
            await phoned.emit("call_updated", {**ringing, "state": "active"})
            await phoned.emit("call_updated", {**ringing, "state": "ended"})
            await phoned.emit("call_ended", {**ringing, "state": "ended"})

            first = await asyncio.wait_for(posted.get(), 1)
            assert "Incoming" in first and "/answer" in first and "/reject" in first
            assert "Call started" in await asyncio.wait_for(posted.get(), 1)
            assert "Call ended" in await asyncio.wait_for(posted.get(), 1)
            await asyncio.sleep(0.05)
            assert posted.empty()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_notifier_messages_for_outgoing_call() -> None:
    notifier = CallNotifier(CalliControl("/nonexistent"))
    call = CallInfo("c", "117", "outgoing", "dialing")
    assert "Dialing" in (notifier.message_for(call, "call_updated") or "")
    ended = CallInfo("c", "117", "outgoing", "ended")
    assert "not connected" in (notifier.message_for(ended, "call_ended") or "")

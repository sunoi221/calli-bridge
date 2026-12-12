"""Client for calli's control socket (`phoned`, protocol v1).

This is the same documented boundary the `phone` CLI uses (calli's
docs/protocol.md): newline-delimited JSON over a Unix socket. The bridge uses
it only to place, answer and end calls and to watch call state, so chat users
can drive the phone the way `phone dial/answer/hangup/watch` does.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("calli_bridge.control")

# One JSON line per message; calli rejects longer lines anyway.
_LINE_LIMIT = 1 << 20


def default_socket_path() -> Path:
    """Mirror calli's own lookup (crates/core/src/socket.rs)."""
    explicit = os.environ.get("CALLI_SOCKET")
    if explicit:
        return Path(explicit)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "calli" / "phoned.sock"
    return Path(f"/tmp/calli-{os.getuid()}/phoned.sock")


@dataclass(frozen=True)
class CallInfo:
    id: str
    number: str
    direction: str  # incoming | outgoing
    state: str  # dialing | ringing | active | ended
    started_at: int | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> CallInfo:
        return cls(
            id=str(data.get("id", "")),
            number=str(data.get("number", "")),
            direction=str(data.get("direction", "")),
            state=str(data.get("state", "")),
            started_at=data.get("started_at"),
        )


@dataclass(frozen=True)
class CallEvent:
    seq: int
    event: str  # call_updated | call_ended
    call: CallInfo


class CalliError(Exception):
    """An error reply from phoned, or the daemon being unreachable."""

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        text = f"{self.message} ({self.code})"
        if self.hint:
            text += f"; {self.hint}"
        return text


class CalliControl:
    """Async client for phoned. Every request uses a fresh connection."""

    def __init__(self, socket_path: str | os.PathLike[str] | None = None) -> None:
        self.socket_path = Path(socket_path) if socket_path else default_socket_path()
        self._ids = itertools.count(1)

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            return await asyncio.open_unix_connection(
                str(self.socket_path), limit=_LINE_LIMIT
            )
        except OSError as error:
            raise CalliError(
                "daemon_unavailable",
                f"cannot connect to phoned at {self.socket_path}: {error}",
                "start it with `phoned --backend hfp --audio` (or set CALLI_SOCKET)",
            ) from error

    async def request(self, cmd: str, **fields: Any) -> dict[str, Any]:
        """Send one command and return its `data`. Raises CalliError."""
        request_id = next(self._ids)
        reader, writer = await self._open()
        try:
            payload = {"id": request_id, "cmd": cmd, **fields}
            writer.write(json.dumps(payload).encode() + b"\n")
            await writer.drain()
            # dial waits for the phone; give it generous time.
            line = await asyncio.wait_for(reader.readline(), timeout=60.0)
        except TimeoutError as error:
            raise CalliError("timeout", f"phoned did not answer `{cmd}`") from error
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        return _parse_reply(line, cmd)

    async def status(self) -> dict[str, Any]:
        return await self.request("status")

    async def current_call(self) -> CallInfo | None:
        call = (await self.status()).get("call")
        return CallInfo.from_json(call) if call else None

    async def dial(self, number: str) -> CallInfo:
        return CallInfo.from_json((await self.request("dial", number=number))["call"])

    async def answer(self) -> CallInfo:
        return CallInfo.from_json((await self.request("answer"))["call"])

    async def hangup(self) -> CallInfo:
        return CallInfo.from_json((await self.request("hangup"))["call"])

    async def watch(self) -> AsyncIterator[CallEvent | None]:
        """Yield call events forever, reconnecting when phoned restarts.

        After every (re)connect it yields `None` once, meaning "events may have
        been missed; take a fresh `status()` snapshot" (protocol.md, watch).
        """
        delay = 1.0
        while True:
            try:
                reader, writer = await self._open()
            except CalliError as error:
                log.warning("%s; retrying in %.0fs", error, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10.0)
                continue
            try:
                request_id = next(self._ids)
                writer.write(
                    json.dumps({"id": request_id, "cmd": "watch"}).encode() + b"\n"
                )
                await writer.drain()
                _parse_reply(await reader.readline(), "watch")
                delay = 1.0
                log.info("watching calls on %s", self.socket_path)
                yield None
                while True:
                    line = await reader.readline()
                    if not line:
                        raise ConnectionResetError("phoned closed the watch stream")
                    event = _parse_event(line)
                    if event is not None:
                        yield event
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - keep watching
                log.warning("call watch interrupted: %s", error)
            finally:
                writer.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 10.0)


def _parse_reply(line: bytes, cmd: str) -> dict[str, Any]:
    if not line:
        raise CalliError("disconnected", f"phoned closed the connection during `{cmd}`")
    try:
        reply = json.loads(line)
    except json.JSONDecodeError as error:
        raise CalliError("protocol_error", f"bad reply to `{cmd}`: {error}") from error
    if reply.get("ok"):
        data = reply.get("data")
        return data if isinstance(data, dict) else {}
    error = reply.get("error") or {}
    raise CalliError(
        str(error.get("code", "unknown")),
        str(error.get("message", f"`{cmd}` failed")),
        error.get("hint"),
    )


def _parse_event(line: bytes) -> CallEvent | None:
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        log.debug("ignoring malformed event line %r", line[:200])
        return None
    if "event" not in message or not isinstance(message.get("data"), dict):
        return None
    return CallEvent(
        seq=int(message.get("seq", 0)),
        event=str(message["event"]),
        call=CallInfo.from_json(message["data"]),
    )

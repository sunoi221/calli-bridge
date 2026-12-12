"""Chat commands that drive the phone through calli, shared by all transports.

Each chat app only has to turn its own messages / slash commands into
`CallCommands.execute(name, argument)` and post the returned text, plus pass
a `notify` coroutine to `watch_calls()` for incoming-call notifications.
Anyone who can post in the configured chat may use the commands; restrict
access with the chat's own membership / channel permissions if needed.

| command            | calli equivalent        |
|--------------------|-------------------------|
| /call <number>     | calli dial <number> --yes |
| /answer            | calli answer            |
| /reject            | calli hangup (while ringing) |
| /hangup            | calli hangup            |
| /status            | calli status            |
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable

from .control import CalliControl, CalliError, CallInfo

log = logging.getLogger("calli_bridge.commands")

# calli accepts digits, + * # - space ( ) up to 32 characters (protocol.md).
_NUMBER = re.compile(r"^[0-9+*#\-() ]{1,32}$")
_COMMAND = re.compile(r"^/([A-Za-z_]+)(?:@\S+)?(?:\s+(.*))?$", re.DOTALL)

COMMANDS: dict[str, str] = {
    "call": "place a call: /call <number>",
    "answer": "answer an incoming call",
    "reject": "reject an incoming call",
    "hangup": "hang up (dialing, ringing or active)",
    "status": "show calli and the current call",
    "help": "list commands",
}
_ALIASES = {"dial": "call", "pickup": "answer", "decline": "reject", "end": "hangup"}

_STATE_LABELS = {
    "dialing": "dialing",
    "ringing": "ringing",
    "active": "active",
    "ended": "ended",
}


def parse_command(text: str) -> tuple[str, str] | None:
    """`/call +81 90...` -> ("call", "+81 90..."). Unknown commands -> None.

    Accepts Telegram's `/cmd@BotName` form and the aliases /dial, /pickup,
    /decline and /end.
    """
    match = _COMMAND.match(text.strip())
    if not match:
        return None
    name = match.group(1).lower()
    name = _ALIASES.get(name, name)
    if name not in COMMANDS:
        return None
    return name, (match.group(2) or "").strip()


def help_text() -> str:
    # Lines must not start with "/": on Telegram the bridge account's own
    # messages are accepted as commands, so a reply must never look like one.
    return "Commands:\n" + "\n".join(
        f"- /{name} — {text}" for name, text in COMMANDS.items()
    )


def describe_call(call: CallInfo) -> str:
    direction = "incoming" if call.direction == "incoming" else "outgoing"
    state = _STATE_LABELS.get(call.state, call.state)
    return f"{direction} {call.number or '(unknown number)'}: {state}"


class CallCommands:
    def __init__(self, control: CalliControl) -> None:
        self.control = control

    async def execute(self, name: str, argument: str = "") -> str:
        """Run one command and return a reply for the chat."""
        try:
            if name == "help":
                return help_text()
            if name == "status":
                return await self._status()
            if name == "call":
                return await self._call(argument)
            if name == "answer":
                call = await self.control.answer()
                return f"Answered. {describe_call(call)}"
            if name == "reject":
                return await self._reject()
            if name == "hangup":
                call = await self.control.hangup()
                return f"Hung up ({call.number or 'the call'})"
        except CalliError as error:
            log.warning("/%s failed: %s", name, error)
            return f"Failed: {error}"
        return f"Unknown command: /{name}\n{help_text()}"

    async def _status(self) -> str:
        status = await self.control.status()
        call = status.get("call")
        backend = status.get("backend", "?")
        if not call:
            return f"calli: connected (backend={backend}). No call."
        return f"calli: connected (backend={backend}). {describe_call(CallInfo.from_json(call))}"

    async def _call(self, number: str) -> str:
        if not number:
            return "Usage: /call <number> (for example /call +819012345678)"
        if not _NUMBER.match(number):
            return "A number may contain digits and + * # - ( ) space only (up to 32 characters)"
        call = await self.control.dial(number)
        return f"Dialing. {describe_call(call)}"

    async def _reject(self) -> str:
        call = await self.control.current_call()
        if call is None:
            return "No incoming call to reject"
        if call.direction != "incoming" or call.state != "ringing":
            return f"Not a ringing incoming call ({describe_call(call)}). Use /hangup to end it"
        await self.control.hangup()
        return f"Rejected the incoming call ({call.number or 'unknown number'})"


class CallNotifier:
    """Turn calli call events into chat messages (one per state change)."""

    def __init__(self, control: CalliControl) -> None:
        self.control = control
        self._seen: dict[str, str] = {}
        self._active_since: dict[str, float] = {}

    async def run(self, notify: Callable[[str], Awaitable[None]]) -> None:
        async for event in self.control.watch():
            if event is None:
                # (Re)connected: catch up with a snapshot, protocol.md §watch.
                try:
                    call = await self.control.current_call()
                except CalliError as error:
                    log.warning("status after watch reconnect failed: %s", error)
                    continue
                if call is not None:
                    await self._send(notify, self.message_for(call, "call_updated"))
                continue
            await self._send(notify, self.message_for(event.call, event.event))

    def message_for(self, call: CallInfo, event: str) -> str | None:
        state = "ended" if event == "call_ended" else call.state
        if self._seen.get(call.id) == state:
            return None
        self._seen[call.id] = state
        number = call.number or "unknown number"
        if state == "ringing" and call.direction == "incoming":
            return f"📞 Incoming: {number}\nAnswer: /answer  Reject: /reject"
        if state == "dialing":
            return f"📞 Dialing: {number} (hang up: /hangup)"
        if state == "ringing":
            return f"📞 Ringing: {number} (hang up: /hangup)"
        if state == "active":
            self._active_since[call.id] = time.monotonic()
            return f"🔊 Call started: {number} (relayed to this voice chat; hang up: /hangup)"
        if state == "ended":
            started = self._active_since.pop(call.id, None)
            if started is None:
                return f"📴 Call ended: {number} (not connected)"
            seconds = int(time.monotonic() - started)
            return f"📴 Call ended: {number} ({seconds // 60}m{seconds % 60:02d}s)"
        return None

    @staticmethod
    async def _send(notify: Callable[[str], Awaitable[None]], text: str | None) -> None:
        if not text:
            return
        try:
            await notify(text)
        except Exception as error:  # noqa: BLE001 - never stop watching
            log.warning("could not post call notification: %s", error)

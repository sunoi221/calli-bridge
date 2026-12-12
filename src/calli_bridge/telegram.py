"""Telegram transport (Telethon + PyTgCalls), with two ways to listen.

Telegram bots cannot join voice calls, so the bridge logs in as a *user*
account. One account can be in a given call from only one place, so the
person listening must use a different account than the bridge.

Modes:

* group (default): the bridge joins the voice chat of `chat_id` (and starts
  one if none is running). Optionally `join_as` a channel the account owns,
  so it shows up as that channel.
* private (`call_user`): while the phone call is active the bridge places a
  one-to-one Telegram call to that user, and ends it when the phone call
  ends. Commands and notifications use the private chat with that user.

Call control: messages `/call <number>`, `/answer`, `/reject`, `/hangup`,
`/status`, `/help` in the command chat. Anyone who can post there may use
them.

PyTgCalls is LGPL-3.0 and is used as an unmodified runtime dependency. See
THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

from .audio import (
    CHAT_RATE,
    FrameChunker,
    Resampler,
    mix,
    mono_to_stereo,
    stereo_to_mono,
)
from .commands import CallCommands, parse_command

log = logging.getLogger("calli_bridge.telegram")

TELEGRAM_RATE = CHAT_RATE
# Telegram calls use 48 kHz stereo, matching PyTgCalls' own examples.
TELEGRAM_CHANNELS = 2
# WebRTC consumes external audio in 10 ms frames (`Add10MsData`); give ntgcalls
# exactly that: 480 samples * 2 channels * 2 bytes.
TELEGRAM_CHUNK_BYTES = TELEGRAM_RATE // 100 * TELEGRAM_CHANNELS * 2  # 1920
# How long a private call may ring before we give up.
PRIVATE_RING_SECONDS = 45


def parse_chat_id(value: str | int) -> int | str:
    """Accept -1001234567890, 1234567890, or @username.

    Also forgives what people copy from Telegram Web's address bar:
    `#-1001234567890_15` or `@-1001234567890` both mean -1001234567890
    (the `_15` part is a message or topic number).
    """
    if isinstance(value, int):
        return value
    text = value.strip()
    numeric = text.lstrip("#@")
    if "_" in numeric and numeric.split("_", 1)[1].isdigit():
        numeric = numeric.split("_", 1)[0]
    try:
        return int(numeric)
    except ValueError:
        return text


async def join_as_options(app, chat) -> list[tuple[int, str]]:  # type: ignore[no-untyped-def]
    """Identities Telegram allows for joining `chat`'s voice chat ("Display me as")."""
    from telethon import utils
    from telethon.tl.functions.phone import GetGroupCallJoinAsRequest

    result = await app(GetGroupCallJoinAsRequest(peer=await app.get_input_entity(chat)))
    names = {u.id: utils.get_display_name(u) for u in result.users}
    names.update({c.id: utils.get_display_name(c) for c in result.chats})
    options: list[tuple[int, str]] = []
    for peer in result.peers:
        peer_id = utils.get_peer_id(peer)
        raw = getattr(peer, "user_id", None) or getattr(peer, "channel_id", None)
        raw = raw or getattr(peer, "chat_id", None)
        options.append((peer_id, names.get(raw, "")))
    return options


async def list_chats(app) -> list[tuple[int, str, str, str]]:  # type: ignore[no-untyped-def]
    """(id, kind, role, title) for every group and channel of the account."""
    rows: list[tuple[int, str, str, str]] = []
    async for dialog in app.iter_dialogs():
        entity = dialog.entity
        if dialog.is_user:
            continue
        if getattr(entity, "broadcast", False):
            kind = "channel"
        elif getattr(entity, "megagroup", False) or dialog.is_group:
            kind = "group"
        else:
            continue
        if getattr(entity, "creator", False):
            role = "owner"
        elif getattr(entity, "admin_rights", None) is not None:
            role = "admin"
        else:
            role = "member"
        rows.append((dialog.id, kind, role, dialog.name or ""))
    return rows


class TelegramTransport:
    name = "telegram"

    def __init__(
        self,
        *,
        api_id: int,
        api_hash: str,
        session: str,
        chat_id: str | int | None = None,
        commands: CallCommands | None = None,
        join_as: str | int | None = None,
        call_user: str | int | None = None,
    ) -> None:
        if chat_id is None and call_user is None:
            raise ValueError("need chat_id (group mode) or call_user (private mode)")
        self.api_id = api_id
        self.api_hash = api_hash
        self.session = session
        self.private = call_user is not None
        # Where the audio goes: the group, or the user we call.
        self.call_target: int | str = parse_chat_id(
            call_user if call_user is not None else chat_id  # type: ignore[arg-type]
        )
        # Where commands and notifications go.
        self.chat_id: int | str = parse_chat_id(
            chat_id if chat_id is not None else call_user  # type: ignore[arg-type]
        )
        self.join_as = parse_chat_id(join_as) if join_as is not None else None
        self.commands = commands
        self._app: Any = None
        self._call: Any = None
        self._device: Any = None
        self._media: Any = None
        self._record: Any = None
        self._me_id: int | None = None
        self._speaker_ids: set[int] = set()
        self._target_id: int | None = None
        self._incoming: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._up = Resampler()
        self._down = Resampler()
        self._chunker = FrameChunker()
        self._in_call = False
        self._phone_active = False
        self._dial_task: asyncio.Task | None = None
        self._send_failing = False
        self._send_errors = 0
        self._self_state = "joining" if not self.private else "idle"
        self._self_task: asyncio.Task | None = None
        self.sent_frames = 0
        self.received_frames = 0

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        try:
            from pytgcalls import PyTgCalls, filters
            from pytgcalls.types import (
                ChatUpdate,
                Device,
                Direction,
                ExternalMedia,
                MediaStream,
                RecordStream,
                StreamFrames,
            )
            from pytgcalls.types.raw import AudioParameters
            from telethon import TelegramClient
        except ImportError as error:  # pragma: no cover - depends on extras
            raise RuntimeError(
                "Telegram support is not installed. "
                "Run `uv sync --extra telegram` (or `pip install -e '.[telegram]'`)."
            ) from error

        self._device = Device
        # Despite the name, AudioParameters.bitrate is the sample rate.
        audio = AudioParameters(bitrate=TELEGRAM_RATE, channels=TELEGRAM_CHANNELS)
        self._media = MediaStream(ExternalMedia.AUDIO, audio)
        self._record = RecordStream(True, audio)

        self._app = TelegramClient(self.session, self.api_id, self.api_hash)
        await self._app.start()
        me = await self._app.get_me()
        self._me_id = me.id
        self._speaker_ids = {me.id}
        log.info(
            "logged in to Telegram as %s (id %s). The person listening must use a "
            "DIFFERENT account: one account can be in a call from only one place, "
            "so joining from the Telegram app with this account kicks the bridge.",
            f"@{me.username}" if getattr(me, "username", None) else me.first_name,
            me.id,
        )
        self._call = PyTgCalls(self._app)
        await self._call.start()

        @self._call.on_update(
            filters.stream_frame(Direction.INCOMING, Device.MICROPHONE)
        )
        async def _on_stream_frames(_call, update: StreamFrames) -> None:
            # One frame per participant (ssrc) for the same time slice: mix
            # them, do not play them one after another.
            voices = [
                stereo_to_mono(frame.frame) for frame in update.frames if frame.frame
            ]
            if not voices:
                return
            for chunk in self._chunker.push(self._down.down(mix(voices))):
                self._offer(chunk)

        @self._call.on_update(filters.chat_update(ChatUpdate.Status.LEFT_CALL))
        async def _on_left(_call, update: ChatUpdate) -> None:
            if self._target_id is not None and update.chat_id != self._target_id:
                return
            self._in_call = False
            log.warning("telegram: left the call (%s)", update.status)
            if self.private and self._phone_active:
                await self._safe_notify(
                    "📴 The Telegram call ended. The phone call is still up"
                    " (hang up: /hangup)"
                )

        if self.commands is not None:
            self._register_commands(self._app, self.commands)

        if self.private:
            entity = await self._app.get_entity(self.call_target)
            self._target_id = entity.id
            log.info(
                "telegram ready (private mode): will call user %s when a phone call "
                "is active; commands and notifications in that private chat",
                self._target_id,
            )
            return

        config = None
        if self.join_as is not None:
            from pytgcalls.types import GroupCallConfig

            try:
                entity = await self._app.get_entity(self.join_as)
            except ValueError:
                # A private channel given by numeric id is only known once the
                # chat list has been loaded into the session cache.
                await self._app.get_dialogs()
                try:
                    entity = await self._app.get_entity(self.join_as)
                except ValueError as error:
                    raise RuntimeError(
                        f"--join-as {self.join_as}: no such channel for this "
                        "account. Run `calli-bridge telegram-chats --join-as-for "
                        "<chat>` to see the allowed identities."
                    ) from error
            peer = await self._app.get_input_entity(entity)
            self._speaker_ids = {entity.id, int(f"-100{entity.id}")}
            config = GroupCallConfig(join_as=peer)
            log.info("joining as %s (id %s)", self.join_as, entity.id)

        log.info("joining Telegram voice chat %s", self.call_target)
        try:
            await self._call.play(self.call_target, self._media, config)
        except Exception as error:
            if self.join_as is None or "peer" not in str(error).lower():
                raise
            await self._explain_join_as(error)
        await self._call.record(self.call_target, self._record, config)
        self._target_id = await self._call.resolve_chat_id(self.call_target)
        self._in_call = True
        log.info(
            "telegram ready (group mode, %d Hz stereo); a voice chat is started "
            "if none is running",
            TELEGRAM_RATE,
        )
        self._self_task = asyncio.create_task(
            self._watch_self(), name="telegram-self-check"
        )

    async def _explain_join_as(self, error: Exception) -> None:
        try:
            options = await join_as_options(self._app, self.call_target)
        except Exception as list_error:
            raise RuntimeError(
                f"Telegram does not allow joining as {self.join_as}: {error}"
            ) from list_error
        lines = "\n".join(f"  {peer_id}  {name}" for peer_id, name in options)
        raise RuntimeError(
            f"Telegram does not allow joining this voice chat as {self.join_as} "
            f"({error}). Allowed --join-as values for this chat:\n{lines}\n"
            "(The first one is usually your own account.)"
        ) from error

    async def stop(self) -> None:
        for task in (self._self_task, self._dial_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self._call is not None and (self._in_call or not self.private):
            try:
                await self._call.leave_call(self.call_target)
            except Exception as error:  # noqa: BLE001 - already gone is fine
                log.debug("leave_call failed: %s", error)
        if self._app is not None:
            try:
                await self._app.disconnect()
            except Exception as error:  # noqa: BLE001
                log.debug("disconnect failed: %s", error)

    # -------------------------------------------------- private call control

    async def set_call_active(self, active: bool) -> None:
        """Called by the bridge when calli's phone call starts or ends."""
        self._phone_active = active
        if not self.private:
            return
        if active and not self._in_call and self._dial_task is None:
            self._dial_task = asyncio.create_task(
                self._ring_user(), name="telegram-private-call"
            )
        elif not active:
            if self._dial_task is not None:
                self._dial_task.cancel()
                await asyncio.gather(self._dial_task, return_exceptions=True)
                self._dial_task = None
            if self._in_call:
                self._in_call = False
                try:
                    await self._call.leave_call(self.call_target)
                    log.info("telegram: ended the private call")
                except Exception as error:  # noqa: BLE001
                    log.debug("leave_call failed: %s", error)

    async def _ring_user(self) -> None:
        from pytgcalls.types import CallConfig

        config = CallConfig(timeout=PRIVATE_RING_SECONDS)
        log.info("telegram: calling user %s", self._target_id)
        self._self_state = "ringing the Telegram user"
        try:
            await self._call.play(self.call_target, self._media, config)
            await self._call.record(self.call_target, self._record, config)
            self._in_call = True
            self._self_state = "in a private call"
            log.info("telegram: private call connected")
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - declined, busy, no answer
            reason = type(error).__name__
            self._self_state = f"private call failed ({reason})"
            log.warning("telegram: private call failed: %s %s", reason, error)
            await self._safe_notify(
                f"Could not connect the Telegram call ({reason})."
                " The phone call is still up (hang up: /hangup)"
            )
        finally:
            self._dial_task = None

    # -------------------------------------------------------------- diagnostics

    async def _watch_self(self) -> None:
        """Group mode: make sure the bridge is in the voice chat and can talk."""
        while True:
            try:
                await self._check_self()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - diagnostics only
                self._self_state = f"unknown ({error})"
                log.debug("participant check failed: %s", error)
            await asyncio.sleep(10.0)

    async def _check_self(self) -> None:
        assert self._call is not None
        participants = await self._call.get_participants(self.call_target) or []
        me = next((p for p in participants if p.user_id in self._speaker_ids), None)
        if self._send_failing:
            # The account may still be listed (joined from the Telegram app),
            # but the bridge's own connection is gone.
            state = "NOT in the call (bridge connection lost)"
        elif me is None:
            state = "NOT in the voice chat"
        elif me.muted_by_admin:
            state = "muted by an admin"
        elif me.muted:
            state = "muted"
        else:
            state = "speaking allowed"
        if state != self._self_state:
            self._self_state = state
            if state == "speaking allowed":
                log.info("telegram: bridge is in the voice chat and unmuted")
            elif state == "muted":
                log.warning("telegram: bridge is muted; unmuting")
                await self._call.unmute(self.call_target)
            else:
                log.warning(
                    "telegram: bridge is %s, so nobody hears the phone. %s",
                    state,
                    "Ask an admin to allow it to speak."
                    if state == "muted by an admin"
                    else "Was it removed, or did this account join from another device?",
                )

    def describe(self) -> str:
        mode = "private" if self.private else "group"
        return (
            f"{mode}: {self._self_state}, sent {self.sent_frames} frames, "
            f"{self._send_errors} send errors"
        )

    # ---------------------------------------------------------------- commands

    def _register_commands(self, app, commands: CallCommands) -> None:  # type: ignore[no-untyped-def]
        from telethon import events

        @app.on(events.NewMessage(chats=[self.chat_id], pattern=r"^/[A-Za-z]"))
        async def _on_command(event) -> None:  # type: ignore[no-untyped-def]
            parsed = parse_command(event.raw_text or "")
            if parsed is None:
                return
            name, argument = parsed
            sender = event.sender_id
            log.info("/%s %s from %s", name, argument, sender)
            try:
                reply = await commands.execute(name, argument)
            except Exception as error:
                log.exception("/%s crashed", name)
                reply = f"Internal error: {error}"
            await event.reply(reply)

    async def notify(self, text: str) -> None:
        if self._app is not None:
            await self._app.send_message(self.chat_id, text)

    async def _safe_notify(self, text: str) -> None:
        try:
            await self.notify(text)
        except Exception as error:  # noqa: BLE001 - notifications are best effort
            log.debug("notify failed: %s", error)

    # ------------------------------------------------------------------- audio

    async def send_frame(self, pcm: bytes) -> None:
        if self._call is None or self._device is None:
            return
        if self.private and not self._in_call:
            return  # nobody to send to between calls
        if self._send_failing:
            # Out of the call: probe once a second instead of failing 50x/s.
            self._send_errors += 1
            if self._send_errors % 50:
                return
        pcm_48k_stereo = mono_to_stereo(self._up.up(pcm))
        try:
            for offset in range(0, len(pcm_48k_stereo), TELEGRAM_CHUNK_BYTES):
                await self._call.send_frame(
                    self.call_target,
                    self._device.MICROPHONE,
                    pcm_48k_stereo[offset : offset + TELEGRAM_CHUNK_BYTES],
                )
            self.sent_frames += 1
            if self._send_failing:
                self._send_failing = False
                log.info("sending to Telegram again")
        except Exception as error:  # noqa: BLE001 - NotInCallError and friends
            if not self._send_failing:
                self._send_errors += 1
                self._send_failing = True
                log.warning(
                    "cannot send to Telegram (%s: %s). The bridge is no longer in "
                    "the call. Most often this account joined the same call from "
                    "the Telegram app (one account = one connection, the bridge "
                    "gets kicked); otherwise the voice chat was ended. Listen with "
                    "a different account and restart the bridge.",
                    type(error).__name__,
                    error,
                )

    async def frames(self) -> AsyncIterator[bytes]:
        while True:
            yield await self._incoming.get()

    def _offer(self, frame: bytes) -> None:
        self.received_frames += 1
        if self._incoming.full():
            try:
                self._incoming.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._incoming.put_nowait(frame)

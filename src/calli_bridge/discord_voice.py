"""Discord voice-channel transport (discord.py + discord-ext-voice-recv).

Sending is plain `discord.AudioSource`. Receiving needs the voice-recv
extension because stable discord.py is send-only. Discord's native format is
48 kHz stereo s16le in 20 ms chunks (3840 bytes).

Discord voice is end-to-end encrypted (DAVE). discord.py encrypts what we
send, but voice-recv only removes the transport encryption, so received Opus
would still be DAVE ciphertext. `install_dave_receive()` adds the missing
DAVE decryption step using discord.py's own session.

Call control: slash commands (/call /answer /reject /hangup /status /help)
registered for the configured guild. Anyone able to use those commands in
the guild may run them.
Call notifications go to the voice channel's text chat (or another channel).
"""

from __future__ import annotations

import asyncio
import collections
import logging
import queue
import threading
from collections.abc import AsyncIterator
from contextlib import suppress

import discord
from discord import app_commands
from discord.ext import voice_recv
from discord.ext.voice_recv.opus import PacketDecoder
from discord.ext.voice_recv.router import PacketRouter

from .audio import (
    FRAME_MS,
    FrameChunker,
    Resampler,
    mix,
    mono_to_stereo,
    stereo_to_mono,
)
from .commands import COMMANDS, CallCommands

log = logging.getLogger("calli_bridge.discord")

DISCORD_RATE = 48_000
DISCORD_SAMPLES = DISCORD_RATE * 20 // 1000  # 960 samples per 20 ms
DISCORD_STEREO_SAMPLES = DISCORD_SAMPLES * 2
DISCORD_FRAME_BYTES = DISCORD_STEREO_SAMPLES * 2  # 3840

_OPUS_SILENCE = b"\xf8\xff\xfe"
_DAVE_MAGIC = b"\xfa\xfa"  # last two bytes of every DAVE-encrypted frame

# Uplink (phone -> Discord): discord.py's player pulls one frame every 20 ms on
# its own clock. Keep the hand-off short so clock drift cannot pile up delay.
_SEND_QUEUE_FRAMES = 6  # 120 ms
# Downlink (Discord -> phone): per speaker, start after 2 frames of jitter
# headroom, never hold more than 5.
_SPEAKER_PREBUFFER = 2
_SPEAKER_MAX_FRAMES = 5


# --------------------------------------------------------------------- DAVE


class _DaveStats:
    decrypted = 0
    passthrough = 0
    dropped = 0
    decode_errors = 0
    last_error: str | None = None


DAVE_STATS = _DaveStats()
_installed = False


def install_dave_receive() -> None:
    """Patch voice-recv so received audio is DAVE-decrypted before Opus decoding.

    Runs on voice-recv's reader thread, once per RTP packet, right after the
    transport layer decrypted it. Without a DAVE session (protocol version 0)
    packets pass through unchanged. Idempotent.
    """
    global _installed
    if _installed:
        return
    _installed = True
    import davey

    original = PacketRouter.feed_rtp
    audio = davey.MediaType.audio

    def feed_rtp(self: PacketRouter, packet) -> None:  # type: ignore[no-untyped-def]
        data = packet.decrypted_data
        vc = self.reader.voice_client
        state = getattr(vc, "_connection", None)
        session = getattr(state, "dave_session", None)
        if (
            session is not None
            and getattr(state, "dave_protocol_version", 0)
            and data
            and data != _OPUS_SILENCE
        ):
            if data[-2:] != _DAVE_MAGIC:
                # Unencrypted Opus (e.g. during a protocol transition).
                DAVE_STATS.passthrough += 1
            else:
                user_id = vc._get_id_from_ssrc(packet.ssrc)
                if user_id is None:
                    # Speaking event not seen yet; cannot pick a key.
                    DAVE_STATS.dropped += 1
                    return
                try:
                    packet.decrypted_data = session.decrypt(user_id, audio, bytes(data))
                    DAVE_STATS.decrypted += 1
                except Exception as error:  # noqa: BLE001 - key not ready yet
                    DAVE_STATS.dropped += 1
                    DAVE_STATS.last_error = str(error)
                    return
        original(self, packet)

    PacketRouter.feed_rtp = feed_rtp  # type: ignore[method-assign]

    # One undecodable packet (e.g. a DAVE frame that arrived before its key)
    # raises OpusError inside voice-recv's router thread, which then stops
    # listening for good: Discord -> phone goes silent for the rest of the run.
    # Replace such a packet with silence and a fresh decoder instead.
    original_decode = PacketDecoder._decode_packet

    def decode_packet(self: PacketDecoder, packet):  # type: ignore[no-untyped-def]
        try:
            return original_decode(self, packet)
        except discord.opus.OpusError as error:
            DAVE_STATS.decode_errors += 1
            DAVE_STATS.last_error = f"opus: {error}"
            self._decoder = discord.opus.Decoder()
            return packet, b"\x00" * DISCORD_FRAME_BYTES

    PacketDecoder._decode_packet = decode_packet  # type: ignore[method-assign]


# -------------------------------------------------------------------- audio


class _PcmSource(discord.AudioSource):
    """An AudioSource fed by the bridge (read on Discord's player thread)."""

    def __init__(self) -> None:
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=_SEND_QUEUE_FRAMES)
        self.reads = 0
        self.underruns = 0

    def push(self, pcm: bytes) -> None:
        try:
            self._queue.put_nowait(pcm)
        except queue.Full:
            with suppress(queue.Empty):
                self._queue.get_nowait()
            with suppress(queue.Full):
                self._queue.put_nowait(pcm)

    def read(self) -> bytes:
        self.reads += 1
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            self.underruns += 1
            return b"\x00" * DISCORD_FRAME_BYTES

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        return None


class _Speaker:
    __slots__ = ("frames", "playing")

    def __init__(self) -> None:
        self.frames: collections.deque[bytes] = collections.deque(
            maxlen=_SPEAKER_MAX_FRAMES
        )
        self.playing = False


class _PcmSink(voice_recv.AudioSink):
    """Collect decoded 48 kHz stereo PCM per speaker (written from voice-recv's
    router thread) so the bridge can mix everyone into one phone stream."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._speakers: dict[int, _Speaker] = {}

    def wants_opus(self) -> bool:
        return False

    def write(self, user, data: voice_recv.VoiceData) -> None:
        pcm = data.pcm
        if not pcm:
            return
        key = getattr(data.packet, "ssrc", None)
        if key is None:
            key = getattr(user, "id", 0)
        with self._lock:
            speaker = self._speakers.get(key)
            if speaker is None:
                speaker = self._speakers[key] = _Speaker()
            speaker.frames.append(pcm)

    def pop_mixed(self) -> bytes | None:
        """One 20 ms 48 kHz *mono* mix of everyone talking, or None."""
        frames: list[bytes] = []
        with self._lock:
            for key, speaker in list(self._speakers.items()):
                if not speaker.playing:
                    if len(speaker.frames) < _SPEAKER_PREBUFFER:
                        continue
                    speaker.playing = True
                if speaker.frames:
                    frames.append(speaker.frames.popleft())
                else:
                    speaker.playing = False
                    del self._speakers[key]
        if not frames:
            return None
        return mix([stereo_to_mono(frame) for frame in frames])

    def cleanup(self) -> None:
        with self._lock:
            self._speakers.clear()


# ---------------------------------------------------------------- transport


class DiscordTransport:
    name = "discord"

    def __init__(
        self,
        *,
        token: str,
        guild_id: int,
        channel_id: int,
        commands: CallCommands | None = None,
        notify_channel_id: int | None = None,
    ) -> None:
        self.token = token
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.commands = commands
        self.notify_channel_id = notify_channel_id or channel_id
        self._bot: discord.Client | None = None
        self._tree: app_commands.CommandTree | None = None
        self._task: asyncio.Task | None = None
        self._vc: voice_recv.VoiceRecvClient | None = None
        self._source = _PcmSource()
        self._sink: _PcmSink | None = None
        self._ready = asyncio.Event()
        self._error: Exception | None = None
        self._up = Resampler()
        self._down = Resampler()
        self._chunker = FrameChunker()
        self.sent_frames = 0
        self.received_frames = 0

    async def start(self) -> None:
        install_dave_receive()
        intents = discord.Intents.default()
        intents.voice_states = True
        self._bot = bot = discord.Client(intents=intents)
        self._sink = _PcmSink()
        if self.commands is not None:
            self._tree = self._register_commands(bot, self.commands)

        @bot.event
        async def on_ready() -> None:
            # on_ready also fires after a gateway reconnect; only join once.
            if self._vc is not None and self._vc.is_connected():
                return
            try:
                if self._tree is not None and not self._ready.is_set():
                    guild = discord.Object(id=self.guild_id)
                    self._tree.copy_global_to(guild=guild)
                    synced = await self._tree.sync(guild=guild)
                    log.info("registered %d slash commands", len(synced))
                await self._join()
            except Exception as error:  # noqa: BLE001 - reported to start()
                self._error = error
            finally:
                self._ready.set()

        task = asyncio.create_task(bot.start(self.token), name="discord-bot")
        self._task = task
        ready = asyncio.create_task(self._ready.wait(), name="discord-ready")
        try:
            done, _ = await asyncio.wait(
                {ready, task},
                timeout=60.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)
        if task in done and not self._ready.is_set():
            error = task.exception()
            raise RuntimeError(f"Discord bot stopped before joining: {error}")
        if self._error is not None:
            raise RuntimeError(
                f"Discord connection failed: {self._error}"
            ) from self._error
        if not self._ready.is_set():
            raise RuntimeError("Discord did not become ready within 60s")

    async def _join(self) -> None:
        assert self._bot is not None and self._sink is not None
        channel = self._bot.get_channel(self.channel_id)
        if channel is None:
            channel = await self._bot.fetch_channel(self.channel_id)
        guild = getattr(channel, "guild", None)
        if guild is not None and guild.id != self.guild_id:
            raise RuntimeError(
                f"voice channel {self.channel_id} belongs to guild "
                f"{guild.id}, not {self.guild_id}"
            )
        if not isinstance(channel, discord.VoiceChannel | discord.StageChannel):
            raise TypeError(f"channel {self.channel_id} is not a voice channel")
        log.info("joining Discord voice channel %s", self.channel_id)
        vc = await channel.connect(cls=voice_recv.VoiceRecvClient, self_deaf=False)
        self._vc = vc
        vc.play(self._source)
        vc.listen(self._sink)
        dave = getattr(getattr(vc, "_connection", None), "dave_protocol_version", 0)
        log.info(
            "discord ready (48 kHz stereo, DAVE %s)",
            f"v{dave}" if dave else "off",
        )

    def _register_commands(
        self, bot: discord.Client, commands: CallCommands
    ) -> app_commands.CommandTree:
        tree = app_commands.CommandTree(bot)

        async def run(
            interaction: discord.Interaction, name: str, arg: str = ""
        ) -> None:
            # dial can take several seconds; Discord wants a reply within 3.
            await interaction.response.defer(thinking=True)
            log.info("/%s %s by %s", name, arg, interaction.user)
            try:
                reply = await commands.execute(name, arg)
            except Exception as error:
                log.exception("/%s crashed", name)
                reply = f"Internal error: {error}"
            await interaction.followup.send(reply)

        @tree.command(name="call", description=COMMANDS["call"])
        @app_commands.describe(number="Phone number (for example +819012345678)")
        async def call(interaction: discord.Interaction, number: str) -> None:
            await run(interaction, "call", number)

        @tree.command(name="answer", description=COMMANDS["answer"])
        async def answer(interaction: discord.Interaction) -> None:
            await run(interaction, "answer")

        @tree.command(name="reject", description=COMMANDS["reject"])
        async def reject(interaction: discord.Interaction) -> None:
            await run(interaction, "reject")

        @tree.command(name="hangup", description=COMMANDS["hangup"])
        async def hangup(interaction: discord.Interaction) -> None:
            await run(interaction, "hangup")

        @tree.command(name="status", description=COMMANDS["status"])
        async def status(interaction: discord.Interaction) -> None:
            await run(interaction, "status")

        @tree.command(name="help", description=COMMANDS["help"])
        async def help_(interaction: discord.Interaction) -> None:
            await run(interaction, "help")

        return tree

    def describe(self) -> str:
        """One line for the bridge's periodic log: is Discord taking our audio?"""
        vc = self._vc
        if vc is None or not vc.is_connected():
            return "NOT connected to the voice channel"
        parts = ["playing" if vc.is_playing() else "NOT playing (player stopped)"]
        voice = getattr(vc.guild.me, "voice", None)
        if voice is not None:
            if voice.mute:
                parts.append("SERVER-MUTED")
            if voice.suppress:
                parts.append("SUPPRESSED (stage: invite the bot to speak)")
            if voice.self_mute:
                parts.append("self-muted")
        state = getattr(vc, "_connection", None)
        version = getattr(state, "dave_protocol_version", 0)
        if version:
            ready = getattr(state, "can_encrypt", False)
            parts.append(f"DAVE v{version} {'ready' if ready else 'NOT ready'}")
        parts.append(
            f"player read {self._source.reads} frames ({self._source.underruns} empty)"
        )
        parts.append(
            f"DAVE rx {DAVE_STATS.decrypted} ok / {DAVE_STATS.dropped} dropped / "
            f"{DAVE_STATS.decode_errors} undecodable"
        )
        if not vc.is_listening():
            parts.append("NOT listening (receive stopped)")
        return ", ".join(parts)

    async def notify(self, text: str) -> None:
        if self._bot is None:
            return
        channel = self._bot.get_channel(self.notify_channel_id)
        if channel is None:
            channel = await self._bot.fetch_channel(self.notify_channel_id)
        await channel.send(text)  # type: ignore[union-attr]

    async def stop(self) -> None:
        if self._vc is not None:
            with suppress(Exception):
                await self._vc.disconnect(force=True)
            self._vc = None
        if self._bot is not None:
            with suppress(Exception):
                await self._bot.close()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def send_frame(self, pcm: bytes) -> None:
        stereo = mono_to_stereo(self._up.up(pcm))
        self._source.push(stereo)
        self.sent_frames += 1
        vc = self._vc
        if vc is not None and vc.is_connected() and not vc.is_playing():
            # discord.py stops the player after a voice reconnect or an error
            # in the player thread; without this the phone is never heard again.
            log.warning("Discord audio player had stopped; restarting it")
            with suppress(Exception):
                vc.play(self._source)
        if (
            vc is not None
            and self._sink is not None
            and vc.is_connected()
            and not vc.is_listening()
        ):
            log.warning("Discord receive had stopped; restarting it")
            with suppress(Exception):
                vc.listen(self._sink)

    async def frames(self) -> AsyncIterator[bytes]:
        """Mix all speakers every 20 ms and yield calli frames."""
        assert self._sink is not None
        loop = asyncio.get_running_loop()
        period = FRAME_MS / 1000.0
        next_tick = loop.time()
        last_dave_log = (0, 0)
        ticks = 0
        while True:
            next_tick += period
            delay = next_tick - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -0.2:
                next_tick = loop.time()
            ticks += 1
            if ticks % 250 == 0:  # every 5 s
                last_dave_log = self._log_dave(last_dave_log)
            mono_48k = self._sink.pop_mixed()
            if mono_48k is None:
                continue
            self.received_frames += 1
            for frame in self._chunker.push(self._down.down(mono_48k)):
                yield frame

    @staticmethod
    def _log_dave(previous: tuple[int, int]) -> tuple[int, int]:
        current = (DAVE_STATS.decrypted, DAVE_STATS.dropped)
        if current != previous:
            log.debug(
                "DAVE receive: %d decrypted, %d passthrough, %d dropped%s",
                DAVE_STATS.decrypted,
                DAVE_STATS.passthrough,
                DAVE_STATS.dropped,
                f" (last error: {DAVE_STATS.last_error})"
                if DAVE_STATS.last_error
                else "",
            )
            if current[1] - previous[1] > 100 and current[0] == previous[0]:
                log.warning(
                    "Discord audio cannot be decrypted (DAVE): %s",
                    DAVE_STATS.last_error,
                )
        return current

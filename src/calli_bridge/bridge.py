"""Pump audio between calli and a chat transport.

The bridge is deliberately small: it keeps a steady 20 ms cadence towards the
chat side (silence while calli has no audio) and forwards chat audio to calli
as it arrives.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import math
from contextlib import suppress

from .audio import FRAME_MS, pcm_to_samples, silence
from .calli import CalliAudio
from .commands import CallNotifier
from .transport import AudioTransport

log = logging.getLogger("calli_bridge.bridge")


class Bridge:
    def __init__(
        self,
        calli: CalliAudio,
        transport: AudioTransport,
        *,
        notifier: CallNotifier | None = None,
    ) -> None:
        self.calli = calli
        self.transport = transport
        self.notifier = notifier
        self._to_chat = 0
        self._to_phone = 0
        # Per-report-window diagnostics: where does audio stop?
        self._window = _Window()

    async def run(self) -> None:
        """Run until cancelled. Cleans up both sides on the way out."""
        calli_task: asyncio.Task | None = None
        tasks: list[asyncio.Task] = []
        try:
            await self.transport.start()
            calli_task = asyncio.create_task(self.calli.run(), name="calli-audio")
            tasks = [
                asyncio.create_task(self._phone_to_chat(), name="phone-to-chat"),
                asyncio.create_task(self._chat_to_phone(), name="chat-to-phone"),
                asyncio.create_task(self._report(), name="bridge-stats"),
            ]
            if hasattr(self.transport, "set_call_active"):
                tasks.append(
                    asyncio.create_task(self._follow_call(), name="follow-call")
                )
            notify = getattr(self.transport, "notify", None)
            if self.notifier is not None and notify is not None:
                tasks.append(
                    asyncio.create_task(
                        self.notifier.run(notify), name="call-notifications"
                    )
                )
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            if calli_task is not None:
                calli_task.cancel()
            pending = [*tasks] if calli_task is None else [*tasks, calli_task]
            await asyncio.gather(*pending, return_exceptions=True)
            with suppress(Exception):
                await self.transport.stop()
            with suppress(Exception):
                await self.calli.close()
            log.info(
                "bridge stopped (%d frames to chat, %d frames to phone)",
                self._to_chat,
                self._to_phone,
            )

    async def _phone_to_chat(self) -> None:
        # Phone audio arrives from `phone audio` in bursts (pw-cat / SCO
        # scheduling), not one frame every 20 ms. A jitter buffer absorbs the
        # bursts and the chat side is fed on a fixed 20 ms cadence; an empty
        # buffer becomes silence so the chat call never stalls.
        buffer = JitterBuffer()

        async def reader() -> None:
            async for frame in self.calli.frames():
                buffer.push(frame)

        reader_task = asyncio.create_task(reader(), name="calli-reader")
        period = FRAME_MS / 1000.0
        loop = asyncio.get_running_loop()
        next_tick = loop.time()
        try:
            while True:
                next_tick += period
                delay = next_tick - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                elif delay < -0.2:
                    # We fell far behind (suspend, slow network). Do not try to
                    # catch up with a burst of frames.
                    next_tick = loop.time()
                frame = buffer.pop()
                if frame is None:
                    frame = silence()
                else:
                    self._window.phone_frames += 1
                    self._window.phone_peak = max(self._window.phone_peak, _peak(frame))
                self._window.phone_dropped += buffer.take_dropped()
                try:
                    await self.transport.send_frame(frame)
                    self._to_chat += 1
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001 - keep the other direction alive
                    log.warning("failed to send audio to chat: %s", error)
        finally:
            reader_task.cancel()
            await asyncio.gather(reader_task, return_exceptions=True)

    async def _chat_to_phone(self) -> None:
        # calli keeps its own 200 ms jitter buffer and plays one frame per
        # 20 ms, so frames are forwarded as they come. A failing transport
        # iterator is restarted instead of silencing this direction for good.
        while True:
            try:
                async for frame in self.transport.frames():
                    await self.calli.send(frame)
                    self._to_phone += 1
                    self._window.chat_frames += 1
                    self._window.chat_peak = max(self._window.chat_peak, _peak(frame))
                return
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - keep the other direction alive
                log.warning("failed to receive audio from chat (retrying): %s", error)
                await asyncio.sleep(1.0)

    async def _follow_call(self) -> None:
        """Tell the transport when calli's phone call starts and ends.

        Uses `phone audio`'s status, so it also works with --no-commands.
        """
        active = False
        while True:
            now = self.calli.status.startswith("in call")
            if now != active:
                active = now
                try:
                    await self.transport.set_call_active(active)  # type: ignore[attr-defined]
                except Exception as error:  # noqa: BLE001 - keep following
                    log.warning("transport could not follow the call: %s", error)
            await asyncio.sleep(0.25)

    async def _report(self) -> None:
        quiet_windows = 0
        while True:
            await asyncio.sleep(5.0)
            window, self._window = self._window, _Window()
            describe = getattr(self.transport, "describe", None)
            extra = ""
            if describe is not None:
                with suppress(Exception):
                    extra = f"; {self.transport.name}: {describe()}"
            log.info(
                "calli=%s; phone->chat %d frames (peak %s, %d dropped), "
                "chat->phone %d frames (peak %s)%s",
                self.calli.status,
                window.phone_frames,
                _dbfs(window.phone_peak),
                window.phone_dropped,
                window.chat_frames,
                _dbfs(window.chat_peak),
                extra,
            )
            # The most common reason for "I cannot hear the phone": calli has an
            # active call but sends this client nothing.
            in_call = self.calli.status.startswith("in call")
            if in_call and window.phone_frames == 0:
                quiet_windows += 1
                if quiet_windows in (1, 6):
                    log.warning(
                        "calli reports an active call but sent no phone audio in 5s. "
                        "Check the `phone audio` log for `bridge started` / "
                        "`waiting for HFP audio nodes`."
                    )
            else:
                quiet_windows = 0


class JitterBuffer:
    """FIFO of 20 ms frames between a bursty producer and a 20 ms consumer.

    * After running dry it waits for `prebuffer` frames (or `prebuffer` ticks)
      before playing again, so a burst is spread out instead of played as
      frame/gap/frame.
    * It holds at most `capacity` frames (oldest dropped), and if it stays
      above `target` it drops one frame now and then, so latency does not
      creep up when the producer's clock is slightly faster.
    """

    def __init__(self, *, prebuffer: int = 3, target: int = 6, capacity: int = 15):
        self._frames: collections.deque[bytes] = collections.deque()
        self.prebuffer = prebuffer
        self.target = target
        self.capacity = capacity
        self._playing = False
        self._waited = 0
        self._over_target = 0
        self._dropped = 0

    def __len__(self) -> int:
        return len(self._frames)

    def push(self, frame: bytes) -> None:
        if len(self._frames) >= self.capacity:
            self._frames.popleft()
            self._dropped += 1
        self._frames.append(frame)

    def pop(self) -> bytes | None:
        if not self._playing:
            if not self._frames:
                self._waited = 0
                return None
            # Wait for a little headroom, but never hold a few frames forever.
            if len(self._frames) < self.prebuffer and self._waited < self.prebuffer:
                self._waited += 1
                return None
            self._waited = 0
            self._playing = True
        if not self._frames:
            self._playing = False
            return None
        if len(self._frames) > self.target:
            self._over_target += 1
            if self._over_target >= 50:  # 1 s above target: trim 20 ms
                self._over_target = 0
                self._frames.popleft()
                self._dropped += 1
        else:
            self._over_target = 0
        return self._frames.popleft()

    def take_dropped(self) -> int:
        dropped, self._dropped = self._dropped, 0
        return dropped


class _Window:
    __slots__ = (
        "chat_frames",
        "chat_peak",
        "phone_dropped",
        "phone_frames",
        "phone_peak",
    )

    def __init__(self) -> None:
        self.phone_dropped = 0
        self.phone_frames = 0
        self.phone_peak = 0
        self.chat_frames = 0
        self.chat_peak = 0


def _peak(frame: bytes) -> int:
    samples = pcm_to_samples(frame)
    return max(max(samples), -min(samples)) if samples else 0


def _dbfs(peak: int) -> str:
    if peak <= 0:
        return "silent"
    return f"{20 * math.log10(peak / 32768):.0f} dBFS"

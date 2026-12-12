"""A transport that needs no chat account.

It sends a sine tone towards the phone and reports what comes back. Use it to
check the calli side (`phone audio`, HFP audio, dialing) before wiring up
Telegram or Discord.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncIterator

from .audio import FRAME_MS, ToneGenerator, rms

log = logging.getLogger("calli_bridge.loopback")


class LoopbackTransport:
    name = "loopback"

    def __init__(self, *, tone_hz: float = 440.0) -> None:
        self._tone_hz = tone_hz
        self._tone = ToneGenerator(tone_hz)
        self._stopped = asyncio.Event()
        self.sent_frames = 0
        self.received_frames = 0

    async def start(self) -> None:
        log.info("loopback ready (sending a %.0f Hz tone to the phone)", self._tone_hz)

    async def stop(self) -> None:
        self._stopped.set()

    async def send_frame(self, pcm: bytes) -> None:
        self.sent_frames += 1
        if self.sent_frames == 1 or self.sent_frames % 50 == 0:
            level = rms(pcm)
            db = 20.0 * math.log10(level) if level > 0 else -120.0
            log.info(
                "phone -> loopback: %d frames, last level %.1f dBFS",
                self.sent_frames,
                db,
            )

    async def frames(self) -> AsyncIterator[bytes]:
        period = FRAME_MS / 1000.0
        loop = asyncio.get_running_loop()
        next_tick = loop.time()
        while not self._stopped.is_set():
            next_tick += period
            delay = next_tick - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                next_tick = loop.time()
            self.received_frames += 1
            yield self._tone.frame()

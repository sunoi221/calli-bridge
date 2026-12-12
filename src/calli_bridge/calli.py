"""Client for `phone audio`'s browser WebSocket.

`phone audio` is the only calli interface this project uses. It is a public,
documented boundary (docs/network-audio.md in calli), so the adapter does not
depend on calli's crates or control protocol.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

import websockets

from .audio import CALLI_BYTES, FrameChunker

log = logging.getLogger("calli_bridge.calli")


class CalliAudio:
    """Keep a WebSocket open to `phone audio` and exchange PCM frames.

    The server sends a text status first ("waiting for an active call",
    "in call with ..."), then binary 640-byte frames while the call is up.
    Audio is only present during an active call; the bridge sends silence to
    the chat side in the meantime.
    """

    def __init__(self, url: str, *, queue_frames: int = 32) -> None:
        self.url = url
        self._ws = None
        self._closed = False
        self._status = "not connected"
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=queue_frames)
        self._chunker = FrameChunker()
        self._busy_logged_at: float | None = None
        self.received_frames = 0
        self.sent_frames = 0

    @property
    def status(self) -> str:
        return self._status

    @property
    def connected(self) -> bool:
        return self._ws is not None

    async def run(self) -> None:
        """Connect, read frames, and reconnect until `close()`."""
        delay = 1.0
        while not self._closed:
            try:
                async with websockets.connect(self.url, max_size=None) as ws:
                    self._ws = ws
                    delay = 1.0
                    log.info("connected to %s", self.url)
                    async for message in ws:
                        if isinstance(message, bytes):
                            self._on_pcm(message)
                        else:
                            self._on_status(message)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - keep retrying
                log.warning("calli audio unavailable: %s", error)
                self._status = f"unavailable: {error}"
            finally:
                self._ws = None
            if not self._closed:
                log.info("reconnecting in %.0fs", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10.0)

    async def send(self, frame: bytes) -> None:
        """Send one frame to the phone. Silently drops it while disconnected."""
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(frame)
            self.sent_frames += 1
        except Exception as error:  # noqa: BLE001 - connection may race
            log.debug("failed to send to calli: %s", error)

    async def frames(self) -> AsyncIterator[bytes]:
        while not self._closed:
            yield await self._frames.get()

    async def close(self) -> None:
        self._closed = True
        ws = self._ws
        if ws is not None:
            await ws.close()

    def _on_status(self, status: str) -> None:
        if status.startswith("busy:"):
            # Repeat (at most once a minute): while another client holds the
            # slot this bridge gets no phone audio at all, and a single early
            # error line is easy to miss.
            now = asyncio.get_running_loop().time()
            if self._busy_logged_at is None or now - self._busy_logged_at > 60:
                self._busy_logged_at = now
                log.error(
                    "%s: this bridge receives NO phone audio. Close the calli "
                    "browser page (also tabs opened via VS Code port forwarding) "
                    "or stop the other calli-bridge.",
                    status,
                )
            self._status = status
            return
        if status == self._status:
            return
        self._status = status
        log.info("calli status: %s", status)

    def _on_pcm(self, pcm: bytes) -> None:
        for frame in self._chunker.push(pcm):
            if len(frame) != CALLI_BYTES:  # pragma: no cover - chunker guarantees it
                continue
            self.received_frames += 1
            if self._frames.full():
                try:
                    self._frames.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self._frames.put_nowait(frame)

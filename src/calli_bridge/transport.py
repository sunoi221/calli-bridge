"""The interface every chat transport implements."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable


@runtime_checkable
class AudioTransport(Protocol):
    """A bidirectional voice endpoint.

    Frames on this interface are always calli frames: 16 kHz mono s16le,
    exactly 640 bytes (20 ms). Each transport resamples to and from its own
    native format.
    """

    name: str

    async def start(self) -> None:
        """Join the chat call and begin producing frames."""

    async def stop(self) -> None:
        """Leave the chat call and release resources."""

    async def send_frame(self, pcm: bytes) -> None:
        """Send one 640-byte frame to the chat side."""

    def frames(self) -> AsyncIterator[bytes]:
        """Yield 640-byte frames received from the chat side."""

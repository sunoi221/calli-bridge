from __future__ import annotations

import asyncio
from contextlib import suppress

from calli_bridge.audio import CALLI_BYTES, silence
from calli_bridge.bridge import Bridge


class FakeCalli:
    def __init__(self) -> None:
        self.status = "test"
        self.incoming: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()
        self.closed = asyncio.Event()
        self._running = asyncio.Event()

    async def run(self) -> None:
        self._running.set()
        await self.closed.wait()

    async def send(self, frame: bytes) -> None:
        await self.sent.put(frame)

    async def frames(self):
        while not self.closed.is_set():
            yield await self.incoming.get()

    async def close(self) -> None:
        self.closed.set()


class FakeTransport:
    name = "fake"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stopped = False
        self.to_chat: asyncio.Queue[bytes] = asyncio.Queue()
        self.from_chat: asyncio.Queue[bytes] = asyncio.Queue()

    async def start(self) -> None:
        self.started.set()

    async def stop(self) -> None:
        self.stopped = True

    async def send_frame(self, pcm: bytes) -> None:
        await self.to_chat.put(pcm)

    async def frames(self):
        while True:
            yield await self.from_chat.get()


async def test_bridge_pumps_both_directions_and_sends_silence() -> None:
    calli = FakeCalli()
    transport = FakeTransport()
    bridge = Bridge(calli, transport)  # type: ignore[arg-type]
    task = asyncio.create_task(bridge.run())

    try:
        await asyncio.wait_for(transport.started.wait(), 1.0)

        # With no calli audio the chat side still gets a steady silent stream.
        first = await asyncio.wait_for(transport.to_chat.get(), 1.0)
        assert first == silence()

        phone_frame = b"\x11" * CALLI_BYTES
        await calli.incoming.put(phone_frame)
        for _ in range(20):
            frame = await asyncio.wait_for(transport.to_chat.get(), 1.0)
            if frame == phone_frame:
                break
        else:
            raise AssertionError("phone frame did not reach the chat transport")

        chat_frame = b"\x22" * CALLI_BYTES
        await transport.from_chat.put(chat_frame)
        assert await asyncio.wait_for(calli.sent.get(), 1.0) == chat_frame
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    assert transport.stopped
    assert calli.closed.is_set()


def test_jitter_buffer_absorbs_bursts_without_loss() -> None:
    from calli_bridge.bridge import JitterBuffer

    buffer = JitterBuffer()
    played = 0
    # 1 s of audio delivered in 100 ms bursts (5 frames), consumed every 20 ms.
    for tick in range(60):
        if tick % 5 == 0 and tick < 50:
            for _ in range(5):
                buffer.push(b"x")
        if buffer.pop() is not None:
            played += 1
    assert played == 50
    assert buffer.take_dropped() == 0


def test_jitter_buffer_trims_latency_and_caps_size() -> None:
    from calli_bridge.bridge import JitterBuffer

    buffer = JitterBuffer(prebuffer=1, target=2, capacity=4)
    for _ in range(6):
        buffer.push(b"x")
    assert len(buffer) == 4
    assert buffer.take_dropped() == 2
    for _ in range(60):
        buffer.push(b"x")
        buffer.pop()
    assert len(buffer) <= 4


async def test_bridge_tells_the_transport_when_the_phone_call_is_active() -> None:
    calli = FakeCalli()
    calli.status = "waiting for an active call"
    transport = FakeTransport()
    seen: list[bool] = []

    async def set_call_active(active: bool) -> None:
        seen.append(active)

    transport.set_call_active = set_call_active  # type: ignore[attr-defined]
    task = asyncio.create_task(Bridge(calli, transport).run())  # type: ignore[arg-type]
    try:
        await asyncio.sleep(0.3)
        calli.status = "in call (audio bridge connected)"
        await asyncio.sleep(0.4)
        calli.status = "waiting for an active call"
        await asyncio.sleep(0.4)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    assert seen == [True, False]

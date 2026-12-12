from __future__ import annotations

import asyncio
from contextlib import suppress

import websockets

from calli_bridge.audio import CALLI_BYTES
from calli_bridge.calli import CalliAudio


async def test_reads_status_and_frames_and_sends_uplink() -> None:
    received: asyncio.Queue[bytes] = asyncio.Queue()

    async def handler(ws) -> None:
        await ws.send("in call with +819012345678 (audio active)")
        await ws.send(b"\x01" * CALLI_BYTES)
        message = await ws.recv()
        await received.put(message)
        await asyncio.sleep(0.05)

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        calli = CalliAudio(f"ws://127.0.0.1:{port}/ws")
        task = asyncio.create_task(calli.run())
        frames = calli.frames()
        try:
            frame = await asyncio.wait_for(frames.__anext__(), 2.0)
            assert frame == b"\x01" * CALLI_BYTES
            assert calli.status.startswith("in call")

            uplink = b"\x02" * CALLI_BYTES
            await calli.send(uplink)
            assert await asyncio.wait_for(received.get(), 2.0) == uplink
        finally:
            await frames.aclose()
            await calli.close()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def test_reassembles_split_frames() -> None:
    async def handler(ws) -> None:
        frame = b"\x03" * CALLI_BYTES
        await ws.send(frame[:200])
        await ws.send(frame[200:])
        await asyncio.sleep(0.1)

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        calli = CalliAudio(f"ws://127.0.0.1:{port}/ws")
        task = asyncio.create_task(calli.run())
        frames = calli.frames()
        try:
            assert await asyncio.wait_for(frames.__anext__(), 2.0) == (
                b"\x03" * CALLI_BYTES
            )
        finally:
            await frames.aclose()
            await calli.close()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

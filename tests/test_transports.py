from __future__ import annotations

import pytest

from calli_bridge.audio import CALLI_BYTES
from calli_bridge.telegram import TelegramTransport


class FakeCall:
    def __init__(self) -> None:
        self.sent: list[tuple[object, object, bytes]] = []

    async def send_frame(self, chat_id, device, data: bytes) -> None:
        self.sent.append((chat_id, device, data))


class FakeDevice:
    MICROPHONE = "microphone"


async def test_telegram_uplink_is_48k_stereo_in_10ms_chunks() -> None:
    transport = TelegramTransport(
        api_id=1,
        api_hash="hash",
        session="test",
        chat_id="-1001234567890",
    )
    call = FakeCall()
    transport._call = call  # type: ignore[assignment]
    transport._device = FakeDevice  # type: ignore[assignment]

    await transport.send_frame(b"\x01" * CALLI_BYTES)

    # One 20 ms calli frame becomes two 10 ms WebRTC frames:
    # 10 ms * 48 kHz * 2 channels * 2 bytes = 1920 bytes each.
    assert len(call.sent) == 2
    assert {device for _, device, _ in call.sent} == {"microphone"}
    assert [len(data) for _, _, data in call.sent] == [1920, 1920]


def test_telegram_accepts_numeric_and_username_chat_ids() -> None:
    numeric = TelegramTransport(api_id=1, api_hash="h", session="s", chat_id="-100123")
    username = TelegramTransport(api_id=1, api_hash="h", session="s", chat_id="@group")
    assert numeric.chat_id == -100123
    assert username.chat_id == "@group"


async def test_discord_uplink_is_48k_stereo_20ms() -> None:
    pytest.importorskip("discord")
    from calli_bridge.discord_voice import DiscordTransport

    class FakeSource:
        def __init__(self) -> None:
            self.pushed: list[bytes] = []

        def push(self, pcm: bytes) -> None:
            self.pushed.append(pcm)

    transport = DiscordTransport(token="token", guild_id=1, channel_id=2)
    source = FakeSource()
    transport._source = source  # type: ignore[assignment]

    await transport.send_frame(b"\x01" * CALLI_BYTES)

    assert len(source.pushed) == 1
    assert len(source.pushed[0]) == 3840


def test_discord_sink_mixes_speakers_after_prebuffer() -> None:
    pytest.importorskip("discord")
    import array

    from calli_bridge.audio import samples_to_pcm
    from calli_bridge.discord_voice import _PcmSink

    class Packet:
        def __init__(self, ssrc: int) -> None:
            self.ssrc = ssrc

    class Data:
        def __init__(self, ssrc: int, value: int) -> None:
            self.packet = Packet(ssrc)
            self.pcm = samples_to_pcm(array.array("h", [value] * 1920))

    sink = _PcmSink()
    sink.write(None, Data(1, 100))
    assert sink.pop_mixed() is None  # waiting for jitter headroom
    sink.write(None, Data(1, 100))
    sink.write(None, Data(2, 50))
    sink.write(None, Data(2, 50))
    mixed = sink.pop_mixed()
    assert mixed is not None
    # 20 ms of 48 kHz mono, both speakers summed (not concatenated).
    assert len(mixed) == 1920
    assert set(array.array("h", mixed)) == {150}


class FakePrivateCall:
    """Records what the transport asks PyTgCalls to do in private mode."""

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.actions: list[str] = []
        self.fail = fail
        self.sent: list[bytes] = []

    async def play(self, target, media, config=None) -> None:
        self.actions.append(f"play {target} {type(config).__name__}")
        if self.fail:
            raise self.fail

    async def record(self, target, stream, config=None) -> None:
        self.actions.append(f"record {target}")

    async def leave_call(self, target) -> None:
        self.actions.append(f"leave {target}")

    async def send_frame(self, target, device, data: bytes) -> None:
        self.sent.append(data)


def _private_transport(call: FakePrivateCall) -> TelegramTransport:
    pytest.importorskip("pytgcalls")
    transport = TelegramTransport(
        api_id=1, api_hash="h", session="s", call_user="@friend"
    )
    transport._call = call  # type: ignore[assignment]
    transport._device = FakeDevice  # type: ignore[assignment]
    transport._target_id = 42
    notes: list[str] = []

    async def notify(text: str) -> None:
        notes.append(text)

    transport.notify = notify  # type: ignore[method-assign]
    transport.notes = notes  # type: ignore[attr-defined]
    return transport


async def test_private_mode_calls_the_user_only_while_the_phone_call_is_up() -> None:
    import asyncio

    call = FakePrivateCall()
    transport = _private_transport(call)
    assert transport.private
    assert transport.chat_id == "@friend"  # commands go to the private chat

    # No phone call yet: nothing is sent, nobody is called.
    await transport.send_frame(b"\x01" * CALLI_BYTES)
    assert call.sent == []

    await transport.set_call_active(True)
    for _ in range(50):
        if transport._in_call:
            break
        await asyncio.sleep(0.01)
    assert call.actions == ["play @friend CallConfig", "record @friend"]

    await transport.send_frame(b"\x01" * CALLI_BYTES)
    assert [len(chunk) for chunk in call.sent] == [1920, 1920]

    await transport.set_call_active(False)
    assert call.actions[-1] == "leave @friend"
    assert not transport._in_call


async def test_private_call_failure_is_reported_in_chat() -> None:
    import asyncio

    call = FakePrivateCall(fail=TimeoutError("no answer"))
    transport = _private_transport(call)
    await transport.set_call_active(True)
    for _ in range(50):
        if transport.notes:  # type: ignore[attr-defined]
            break
        await asyncio.sleep(0.01)
    assert "Could not connect" in transport.notes[0]  # type: ignore[attr-defined]
    assert not transport._in_call


def test_telegram_needs_a_group_or_a_user() -> None:
    with pytest.raises(ValueError):
        TelegramTransport(api_id=1, api_hash="h", session="s")


def test_chat_ids_copied_from_telegram_web_are_accepted() -> None:
    from calli_bridge.telegram import parse_chat_id

    assert parse_chat_id("@-1001234567890_1") == -1001234567890
    assert parse_chat_id("#-1001234_15") == -1001234
    assert parse_chat_id(" -100555 ") == -100555
    assert parse_chat_id("@my_channel") == "@my_channel"

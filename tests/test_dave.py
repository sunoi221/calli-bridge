"""The DAVE receive hook, exercised with fake voice-recv objects."""

from __future__ import annotations

import pytest

pytest.importorskip("discord")
pytest.importorskip("davey")

from discord.ext.voice_recv.router import PacketRouter

from calli_bridge import discord_voice


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[tuple[int, bytes]] = []

    def decrypt(self, user_id: int, media_type, packet: bytes) -> bytes:
        self.calls.append((user_id, packet))
        if packet.startswith(b"bad"):
            raise ValueError("no key for user")
        return b"opus:" + packet[:-2]


class FakeState:
    def __init__(self, version: int) -> None:
        self.dave_protocol_version = version
        self.dave_session = FakeSession()


class FakeVoiceClient:
    def __init__(self, version: int, ssrc_map: dict[int, int]) -> None:
        self._connection = FakeState(version)
        self._map = ssrc_map

    def _get_id_from_ssrc(self, ssrc: int) -> int | None:
        return self._map.get(ssrc)


class FakeReader:
    def __init__(self, vc: FakeVoiceClient) -> None:
        self.voice_client = vc


class Packet:
    def __init__(self, ssrc: int, data: bytes) -> None:
        self.ssrc = ssrc
        self.decrypted_data = data


@pytest.fixture
def router(monkeypatch: pytest.MonkeyPatch):
    fed: list[bytes] = []
    monkeypatch.setattr(
        PacketRouter, "feed_rtp", lambda self, packet: fed.append(packet.decrypted_data)
    )
    monkeypatch.setattr(discord_voice, "_installed", False)
    discord_voice.install_dave_receive()

    def make(version: int, ssrc_map: dict[int, int]):
        instance = object.__new__(PacketRouter)
        instance.reader = FakeReader(FakeVoiceClient(version, ssrc_map))  # type: ignore[attr-defined]
        return instance

    return make, fed


def test_encrypted_frames_are_decrypted_with_the_speaker_id(router) -> None:
    make, fed = router
    instance = make(1, {111: 999})
    instance.feed_rtp(Packet(111, b"cipher\xfa\xfa"))
    assert fed == [b"opus:cipher"]
    assert instance.reader.voice_client._connection.dave_session.calls == [
        (999, b"cipher\xfa\xfa")
    ]


def test_plain_and_silence_frames_pass_through(router) -> None:
    make, fed = router
    instance = make(1, {111: 999})
    instance.feed_rtp(Packet(111, b"plain-opus"))
    instance.feed_rtp(Packet(111, b"\xf8\xff\xfe"))
    assert fed == [b"plain-opus", b"\xf8\xff\xfe"]


def test_undecryptable_or_unknown_speaker_is_dropped(router) -> None:
    make, fed = router
    instance = make(1, {111: 999})
    instance.feed_rtp(Packet(111, b"bad\xfa\xfa"))
    instance.feed_rtp(Packet(222, b"cipher\xfa\xfa"))
    assert fed == []


def test_no_dave_session_means_no_change(router) -> None:
    make, fed = router
    instance = make(0, {})
    instance.feed_rtp(Packet(111, b"x\xfa\xfa"))
    assert fed == [b"x\xfa\xfa"]

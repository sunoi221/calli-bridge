from __future__ import annotations

import array
import math

from calli_bridge.audio import (
    CALLI_BYTES,
    CALLI_SAMPLES,
    FrameChunker,
    Resampler,
    ToneGenerator,
    mix,
    mono_to_stereo,
    pcm_to_samples,
    rms,
    samples_to_pcm,
    silence,
    stereo_to_mono,
)


def pcm(*values: int) -> bytes:
    return samples_to_pcm(array.array("h", values))


def test_calli_frame_is_640_bytes() -> None:
    assert CALLI_SAMPLES == 320
    assert CALLI_BYTES == 640
    assert len(silence()) == CALLI_BYTES


def test_upsample_is_exactly_three_times_and_keeps_constant_level() -> None:
    resampler = Resampler()
    source = pcm(*([1000] * CALLI_SAMPLES))
    assert len(resampler.up(source)) == CALLI_BYTES * 3
    # After the filter has settled (first frame), a constant stays constant.
    settled = pcm_to_samples(resampler.up(source))
    assert all(abs(sample - 1000) <= 2 for sample in settled)


def test_downsample_returns_one_third_and_keeps_remainder() -> None:
    resampler = Resampler()
    source = pcm(*([1000] * (CALLI_SAMPLES * 3)))
    assert len(resampler.down(source)) == CALLI_BYTES

    # Deliver the same amount in two uneven chunks. No samples may be lost.
    resampler = Resampler()
    first = resampler.down(source[:1000])
    second = resampler.down(source[1000:])
    assert len(first) % 2 == 0
    assert len(first) + len(second) == CALLI_BYTES


def test_upsample_then_downsample_preserves_length_and_constant() -> None:
    resampler = Resampler()
    source = pcm(*([1234] * CALLI_SAMPLES))
    assert len(resampler.down(resampler.up(source))) == CALLI_BYTES
    settled = pcm_to_samples(resampler.down(resampler.up(source)))
    assert all(abs(sample - 1234) <= 3 for sample in settled)


def _sine(hz: float, rate: int, count: int, amplitude: int = 10_000) -> bytes:
    return pcm(
        *(int(amplitude * math.sin(2 * math.pi * hz * i / rate)) for i in range(count))
    )


def test_downsample_removes_content_above_8khz_instead_of_aliasing() -> None:
    speech = Resampler().down(_sine(1_000, 48_000, 48_000))
    hiss = Resampler().down(_sine(12_000, 48_000, 48_000))
    assert rms(speech[3200:]) > 0.2
    assert rms(hiss[3200:]) < 0.002


def test_resampling_frame_by_frame_matches_one_pass() -> None:
    """State is carried between 20 ms frames, so there are no seams."""
    signal = _sine(440, 16_000, CALLI_SAMPLES * 5)
    whole = Resampler().up(signal)
    resampler = Resampler()
    framed = b"".join(
        resampler.up(signal[i : i + CALLI_BYTES])
        for i in range(0, len(signal), CALLI_BYTES)
    )
    assert framed == whole


def test_mix_sums_and_clips() -> None:
    assert mix([pcm(100, -100), pcm(50, 50)]) == pcm(150, -50)
    assert mix([pcm(30000), pcm(30000)]) == pcm(32767)
    assert mix([pcm(1, 2, 3), pcm(1)]) == pcm(2, 2, 3)
    assert mix([pcm(7)]) == pcm(7)


def test_stereo_roundtrip() -> None:
    mono = pcm(*range(-100, 100))
    stereo = mono_to_stereo(mono)
    assert len(stereo) == len(mono) * 2
    assert stereo_to_mono(stereo) == mono


def test_chunker_emits_only_whole_frames() -> None:
    chunker = FrameChunker()
    frames = chunker.push(b"a" * (CALLI_BYTES * 2 + 7))
    assert len(frames) == 2
    assert all(len(frame) == CALLI_BYTES for frame in frames)
    # The 7 leftover "a" bytes are completed by the next push.
    assert chunker.push(b"b" * (CALLI_BYTES - 7)) == [
        b"a" * 7 + b"b" * (CALLI_BYTES - 7)
    ]


def test_tone_is_one_frame() -> None:
    tone = ToneGenerator(440.0)
    frame = tone.frame()
    assert len(frame) == CALLI_BYTES
    assert any(pcm_to_samples(frame))

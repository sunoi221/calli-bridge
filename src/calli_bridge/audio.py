"""PCM helpers shared by all transports.

calli's wire format is fixed:

* 16 kHz, mono, signed 16-bit little-endian
* 20 ms frames = 320 samples = 640 bytes

Telegram group calls and Discord voice channels both use 48 kHz internally,
so every transport converts at its own edge. Keeping 16 kHz/640-byte frames
as the internal currency makes the bridge itself tiny and easy to test.
"""

from __future__ import annotations

import array
import math
import operator
import sys

CALLI_RATE = 16_000
FRAME_MS = 20
CALLI_SAMPLES = CALLI_RATE * FRAME_MS // 1000
CALLI_BYTES = CALLI_SAMPLES * 2

CHAT_RATE = 48_000
UPSAMPLE = CHAT_RATE // CALLI_RATE  # 3


def silence() -> bytes:
    """One calli frame of silence."""
    return b"\x00" * CALLI_BYTES


def pcm_to_samples(pcm: bytes) -> array.array:
    """Decode s16le bytes. A trailing odd byte is ignored."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def samples_to_pcm(samples: array.array) -> bytes:
    """Encode samples as s16le bytes."""
    out = array.array("h", samples)
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def rms(pcm: bytes) -> float:
    """Root-mean-square of s16le samples, normalised to 0.0..1.0."""
    samples = pcm_to_samples(pcm)
    if not samples:
        return 0.0
    total = sum(sample * sample for sample in samples)
    return math.sqrt(total / len(samples)) / 32768.0


def _lowpass_taps(count: int, cutoff_hz: float, rate: int) -> list[float]:
    """Windowed-sinc (Blackman) low-pass filter, normalised to unity DC gain."""
    centre = (count - 1) / 2.0
    taps: list[float] = []
    for index in range(count):
        x = index - centre
        if x == 0:
            ideal = 2.0 * cutoff_hz / rate
        else:
            ideal = math.sin(2.0 * math.pi * cutoff_hz / rate * x) / (math.pi * x)
        window = (
            0.42
            - 0.5 * math.cos(2.0 * math.pi * index / (count - 1))
            + 0.08 * math.cos(4.0 * math.pi * index / (count - 1))
        )
        taps.append(ideal * window)
    total = sum(taps)
    return [tap / total for tap in taps]


# 48 taps at 48 kHz: pass band up to ~6.5 kHz, stop band above 8 kHz (the
# 16 kHz Nyquist limit). Symmetric, so it needs no reversal when convolving.
_FILTER_TAPS = 48
_TAPS = _lowpass_taps(_FILTER_TAPS, 7_200.0, CHAT_RATE)
# Polyphase split for 3x interpolation: phase p uses taps p, p+3, p+6, ...
# reversed so that it lines up with a slice of the oldest..newest input.
_PHASES = [
    [3.0 * tap for tap in reversed(_TAPS[phase::UPSAMPLE])] for phase in range(UPSAMPLE)
]
_PHASE_TAPS = _FILTER_TAPS // UPSAMPLE


def _clip(value: float) -> int:
    if value >= 32767.0:
        return 32767
    if value <= -32768.0:
        return -32768
    return round(value)


class Resampler:
    """Stateful conversion between calli's 16 kHz and 48 kHz mono PCM.

    Both directions use the same windowed-sinc low-pass filter: upsampling is
    polyphase interpolation (no imaging), downsampling filters before keeping
    every third sample (no aliasing of 8-24 kHz content into the phone band).
    Filter history is kept between calls, so 20 ms frames join without clicks.
    Use one instance per direction and per stream.
    """

    def __init__(self) -> None:
        self._up_history: list[int] = [0] * (_PHASE_TAPS - 1)
        self._down_history: list[int] = [0] * (_FILTER_TAPS - 1)

    def up(self, pcm_16k: bytes) -> bytes:
        """16 kHz mono -> 48 kHz mono (three output samples per input)."""
        samples = pcm_to_samples(pcm_16k)
        if not samples:
            return b""
        buffer = self._up_history + samples.tolist()
        out = array.array("h")
        append = out.append
        phase0, phase1, phase2 = _PHASES
        for index in range(len(samples)):
            window = buffer[index : index + _PHASE_TAPS]
            append(_clip(sum(map(operator.mul, window, phase0))))
            append(_clip(sum(map(operator.mul, window, phase1))))
            append(_clip(sum(map(operator.mul, window, phase2))))
        self._up_history = buffer[len(buffer) - (_PHASE_TAPS - 1) :]
        return samples_to_pcm(out)

    def down(self, pcm_48k: bytes) -> bytes:
        """48 kHz mono -> 16 kHz mono. Input may be any length."""
        samples = pcm_to_samples(pcm_48k)
        if not samples:
            return b""
        buffer = self._down_history + samples.tolist()
        out = array.array("h")
        append = out.append
        taps = _TAPS
        start = 0
        while start + _FILTER_TAPS <= len(buffer):
            append(
                _clip(
                    sum(map(operator.mul, buffer[start : start + _FILTER_TAPS], taps))
                )
            )
            start += UPSAMPLE
        self._down_history = buffer[start:]
        return samples_to_pcm(out)


def mix(frames: list[bytes]) -> bytes:
    """Sum s16le PCM buffers (one per speaker) with clipping.

    Shorter buffers are treated as padded with silence.
    """
    if not frames:
        return b""
    if len(frames) == 1:
        return frames[0]
    decoded = [pcm_to_samples(frame) for frame in frames]
    length = max(len(samples) for samples in decoded)
    total = [0] * length
    for samples in decoded:
        for index, sample in enumerate(samples):
            total[index] += sample
    out = array.array("h", (_clip(value) for value in total))
    return samples_to_pcm(out)


def mono_to_stereo(pcm_mono: bytes) -> bytes:
    """Duplicate each mono sample into left and right."""
    samples = pcm_to_samples(pcm_mono)
    out = array.array("h")
    append = out.append
    for sample in samples:
        append(sample)
        append(sample)
    return samples_to_pcm(out)


def stereo_to_mono(pcm_stereo: bytes) -> bytes:
    """Average left and right into mono."""
    samples = pcm_to_samples(pcm_stereo)
    out = array.array("h")
    append = out.append
    for index in range(0, len(samples) - 1, 2):
        append((samples[index] + samples[index + 1]) // 2)
    return samples_to_pcm(out)


class FrameChunker:
    """Collect arbitrary PCM bytes and emit fixed-size frames."""

    def __init__(
        self, frame_bytes: int = CALLI_BYTES, max_buffer: int = CALLI_BYTES * 200
    ):
        self.frame_bytes = frame_bytes
        self.max_buffer = max_buffer
        self._buffer = bytearray()

    def push(self, data: bytes) -> list[bytes]:
        self._buffer.extend(data)
        # A stalled consumer must not grow this forever.
        if len(self._buffer) > self.max_buffer:
            del self._buffer[: len(self._buffer) - self.max_buffer]
        frames: list[bytes] = []
        while len(self._buffer) >= self.frame_bytes:
            frames.append(bytes(self._buffer[: self.frame_bytes]))
            del self._buffer[: self.frame_bytes]
        return frames


class ToneGenerator:
    """A simple sine generator used by the loopback transport."""

    def __init__(self, hz: float = 440.0, amplitude: int = 12_000) -> None:
        self.step = 2.0 * math.pi * hz / CALLI_RATE
        self.amplitude = amplitude
        self.phase = 0.0

    def frame(self) -> bytes:
        samples = array.array("h")
        append = samples.append
        for _ in range(CALLI_SAMPLES):
            append(int(self.amplitude * math.sin(self.phase)))
            self.phase = (self.phase + self.step) % (2.0 * math.pi)
        return samples_to_pcm(samples)

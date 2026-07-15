"""PCM16 downsampler + chunker (port of PCM16AudioProcessor.swift)."""
from __future__ import annotations

import threading
from math import gcd
from typing import Callable, Optional

import numpy as np
from scipy.signal import resample_poly


class PCM16Downsampler:
    """Stateful Float32 PCM to mono PCM16 streaming resampler.

    ``scipy.signal.resample_poly`` is zero-phase and pads both ends of every
    array. Calling it independently for each capture callback therefore resets
    its FIR filter and rounds the output length once per block. We keep a small
    overlap on both sides, align retained windows to the rational resampling
    phase, and emit only samples whose right-hand filter context is complete.
    """

    def __init__(self, target_rate: int = 16000) -> None:
        self.target_rate = target_rate
        self._src_rate: Optional[int] = None
        self._up = 1
        self._down = 1
        self._guard_input_samples = 0
        self._input_buffer = np.empty(0, dtype=np.float32)
        self._buffer_start = 0
        self._total_input = 0
        self._next_output = 0

    def reset(self) -> None:
        """Discard streaming filter/phase state."""
        self._src_rate = None
        self._up = 1
        self._down = 1
        self._guard_input_samples = 0
        self._input_buffer = np.empty(0, dtype=np.float32)
        self._buffer_start = 0
        self._total_input = 0
        self._next_output = 0

    def _configure_rate(self, src_rate: int) -> None:
        self.reset()
        self._src_rate = src_rate
        g = gcd(src_rate, self.target_rate)
        self._up = self.target_rate // g
        self._down = src_rate // g
        # resample_poly's default FIR uses half_len = 10 * max(up, down),
        # plus phase-alignment padding of at most ``down``. Convert that to
        # source samples and keep a few extra samples for rounding safety.
        half_len = 10 * max(self._up, self._down)
        self._guard_input_samples = (
            (half_len + self._down + self._up - 1) // self._up + 4
        )

    @staticmethod
    def _ceil_div(numerator: int, denominator: int) -> int:
        return (numerator + denominator - 1) // denominator

    def _resample_stream(self, mono: np.ndarray) -> np.ndarray:
        if self._input_buffer.size:
            self._input_buffer = np.concatenate((self._input_buffer, mono))
        else:
            self._input_buffer = mono.copy()
        self._total_input += int(mono.size)

        # Delay only the small right-hand FIR guard. This is a fixed latency,
        # not a per-block loss or rounding error.
        safe_input_end = max(
            0, self._total_input - self._guard_input_samples
        )
        safe_output_end = self._ceil_div(
            safe_input_end * self._up, self._down
        )
        if safe_output_end <= self._next_output:
            return np.empty(0, dtype=np.float32)

        resampled = resample_poly(self._input_buffer, self._up, self._down)
        # _buffer_start is always a multiple of ``down``, so this maps exactly
        # onto the global output phase instead of restarting it per window.
        buffer_output_start = self._buffer_start * self._up // self._down
        local_start = self._next_output - buffer_output_start
        local_end = safe_output_end - buffer_output_start
        local_start = max(0, local_start)
        local_end = min(int(resampled.size), local_end)
        if local_end <= local_start:
            return np.empty(0, dtype=np.float32)

        output = np.asarray(
            resampled[local_start:local_end], dtype=np.float32
        ).copy()
        self._next_output = buffer_output_start + local_end

        # Retain enough real input on the left for the next FIR window. Align
        # the new start to a denominator boundary to preserve output phase.
        next_input_center = self._next_output * self._down // self._up
        wanted_start = max(
            0, next_input_center - self._guard_input_samples
        )
        new_start = (wanted_start // self._down) * self._down
        drop = new_start - self._buffer_start
        if drop > 0:
            self._input_buffer = self._input_buffer[drop:].copy()
            self._buffer_start = new_start
        return output

    def convert(self, samples: np.ndarray, src_rate: int) -> bytes:
        """samples: (frames, channels) or (frames,) float32."""
        if samples.size == 0 or src_rate <= 0:
            return b""

        if samples.ndim == 2:
            mono = samples.mean(axis=1)
        else:
            mono = samples
        mono = np.asarray(mono, dtype=np.float32).reshape(-1)

        if self._src_rate != src_rate:
            self._configure_rate(src_rate)

        if self._up == self._down:
            resampled = mono
        else:
            resampled = self._resample_stream(mono)

        clipped = np.clip(resampled, -1.0, 1.0)
        int16 = (clipped * 32767.0).astype("<i2")  # little-endian int16
        return int16.tobytes()


class PCM16Chunker:
    """Accumulate PCM16 bytes and emit fixed-size chunks (thread-safe)."""

    def __init__(
        self, chunk_size: int = 3200, on_chunk: Optional[Callable[[bytes], None]] = None
    ) -> None:
        self.chunk_size = chunk_size
        self.on_chunk = on_chunk
        self._lock = threading.Lock()
        self._pending = bytearray()

    def append(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            self._pending.extend(data)
            while len(self._pending) >= self.chunk_size:
                chunk = bytes(self._pending[: self.chunk_size])
                del self._pending[: self.chunk_size]
                cb = self.on_chunk
                if cb is not None:
                    cb(chunk)

    def reset(self) -> None:
        with self._lock:
            self._pending.clear()

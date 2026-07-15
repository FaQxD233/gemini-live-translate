import unittest

import numpy as np
from scipy.signal import resample_poly

from pcm_processor import PCM16Downsampler


class StreamingResamplerTests(unittest.TestCase):
    def test_block_stream_matches_one_shot_resampling_without_drift(self):
        rng = np.random.default_rng(20260715)
        for source_rate in (44100, 48000):
            with self.subTest(source_rate=source_rate):
                samples = (
                    rng.standard_normal(1024 * 80).astype(np.float32) * 0.1
                )
                converter = PCM16Downsampler(target_rate=16000)
                blocks = []
                for offset in range(0, samples.size, 1024):
                    converted = converter.convert(
                        samples[offset : offset + 1024], source_rate
                    )
                    if converted:
                        blocks.append(np.frombuffer(converted, dtype="<i2"))

                streamed = np.concatenate(blocks)
                divisor = np.gcd(source_rate, 16000)
                expected_float = resample_poly(
                    samples, 16000 // divisor, source_rate // divisor
                )
                expected = (
                    np.clip(expected_float, -1.0, 1.0) * 32767.0
                ).astype("<i2")

                # The streaming implementation intentionally holds only a
                # fixed FIR guard (about 12 output samples), not an error that
                # grows once per input block.
                self.assertLessEqual(expected.size - streamed.size, 16)
                np.testing.assert_array_equal(
                    streamed, expected[: streamed.size]
                )

    def test_reset_starts_a_fresh_resampling_phase(self):
        samples = np.linspace(-0.5, 0.5, 4096, dtype=np.float32)
        converter = PCM16Downsampler(target_rate=16000)
        first = converter.convert(samples, 48000)
        converter.reset()
        second = converter.convert(samples, 48000)
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()

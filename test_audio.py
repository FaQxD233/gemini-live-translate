import unittest
from unittest.mock import patch

import numpy as np

from audio import AudioCapture, AudioPlayer


class AudioPlayerBufferTests(unittest.TestCase):
    def test_clear_discards_interrupted_audio_without_opening_device(self):
        player = AudioPlayer()
        player.enqueue_pcm16(b"\x01\x00" * 128)
        self.assertEqual(player._buffer_samples, 128)
        player.clear()
        self.assertEqual(player._buffer_samples, 0)
        self.assertFalse(player._buffers)

class ProcessExcludingLoopbackTests(unittest.TestCase):
    def test_capture_block_is_not_silenced(self):
        capture = AudioCapture("system", lambda chunk: None)
        source = np.ones(320, dtype=np.float32).tobytes()
        pcm = capture._convert_capture_block(source, 16000, 1)
        self.assertEqual(len(pcm), 320 * 2)
        self.assertTrue(np.all(np.frombuffer(pcm, dtype="<i2") > 0))

    def test_capture_callback_queues_format_metadata(self):
        capture = AudioCapture("system", lambda chunk: None)
        capture._samplerate = 48000
        capture._channels = 2
        capture._callback(b"\x00" * (128 * 2 * 4), 128, None, 0)
        _data, rate, channels = capture._queue.get_nowait()
        self.assertEqual((rate, channels), (48000, 2))

    @patch("audio.ProcessLoopbackCapture")
    def test_exclusion_uses_native_backend_instead_of_endpoint_loopback(
        self, backend_type
    ):
        capture = AudioCapture(
            "system", lambda chunk: None, exclude_own_process=True
        )
        capture.start()
        try:
            backend_type.assert_called_once()
            backend_type.return_value.start.assert_called_once_with()
        finally:
            capture.stop()
        backend_type.return_value.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

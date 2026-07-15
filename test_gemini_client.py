import asyncio
import time
import types
import unittest

from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from gemini_client import (
    GeminiClient,
    _close_details,
    _is_reconnectable_close_code,
    _should_reset_reconnect_backoff,
)


class GeminiLifecycleTests(unittest.TestCase):
    def test_stop_cancels_an_inflight_connection_task(self):
        client = GeminiClient()

        async def blocked_connection(self, session_id):
            await asyncio.sleep(5.0)

        client._main = types.MethodType(blocked_connection, client)
        try:
            self.assertEqual(client.start(), 1)
            self._wait_until(lambda: client._main_task is not None)

            started = time.monotonic()
            client.stop()
            self._wait_until(lambda: not client.is_stopping())
            self.assertLess(time.monotonic() - started, 1.0)

            # The worker reference is already clear, so a replacement can
            # start immediately instead of hitting the old 300 ms race.
            self.assertEqual(client.start(), 2)
        finally:
            client.stop()
            self._wait_until(lambda: not client.is_stopping())

    def test_interrupted_server_content_emits_playback_signal(self):
        client = GeminiClient()
        interrupted = []
        audio = []
        client.playbackInterrupted.connect(interrupted.append)
        client.audioChunk.connect(lambda session_id, data: audio.append(data))
        asyncio.run(
            client._handle_root(
                42,
                {
                    "serverContent": {
                        "interrupted": True,
                        "modelTurn": {
                            "parts": [{"inlineData": {"data": "AAA="}}]
                        },
                    }
                },
            )
        )
        self.assertEqual(interrupted, [42])
        self.assertEqual(audio, [])

    @staticmethod
    def _wait_until(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() >= deadline:
                raise AssertionError("condition was not reached before timeout")
            time.sleep(0.01)


class ReconnectCloseCodeTests(unittest.TestCase):
    def test_extracts_received_close_code_and_reason(self):
        error = ConnectionClosedError(Close(1008, "policy"), None, None)
        self.assertEqual(_close_details(error), (1008, "policy"))

    def test_transient_service_close_codes_are_retried(self):
        for code in (None, 1000, 1001, 1006, 1011, 1012, 1013, 1014):
            with self.subTest(code=code):
                self.assertTrue(_is_reconnectable_close_code(code))

    def test_policy_and_protocol_close_codes_stop_reconnecting(self):
        for code in (1002, 1003, 1007, 1008, 1009, 4001, 4401):
            with self.subTest(code=code):
                self.assertFalse(_is_reconnectable_close_code(code))

    def test_backoff_resets_only_after_a_stable_connection(self):
        self.assertFalse(_should_reset_reconnect_backoff(False, 60.0))
        self.assertFalse(_should_reset_reconnect_backoff(True, 9.99))
        self.assertTrue(_should_reset_reconnect_backoff(True, 10.0))


if __name__ == "__main__":
    unittest.main()

import asyncio
import time
import types
import unittest

from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from gemini_client import (
    LONG_LIVED_CONNECTION_SEC,
    GeminiClient,
    _close_details,
    _is_reconnectable_close_code,
    _should_reconnect_after_close,
    _should_reset_reconnect_backoff,
    build_setup,
)


class SetupPayloadTests(unittest.TestCase):
    def test_compression_uses_server_defaults(self):
        # Explicit "0" values are rejected with close 1007
        # "context_window_compression.trigger_tokens must be positive".
        setup = build_setup("models/m", "zh-CN", False)
        self.assertEqual(
            setup["contextWindowCompression"], {"slidingWindow": {}}
        )

    def test_translation_config_and_prompt(self):
        setup = build_setup("models/m", "ja", True, "  be formal  ")
        self.assertEqual(setup["model"], "models/m")
        self.assertEqual(
            setup["generationConfig"]["translationConfig"],
            {"targetLanguageCode": "ja", "echoTargetLanguage": True},
        )
        self.assertEqual(
            setup["systemInstruction"], {"parts": [{"text": "be formal"}]}
        )
        self.assertNotIn("systemInstruction", build_setup("m", "ja", False))

    def test_session_resumption_handle(self):
        self.assertEqual(build_setup("m", "en", False)["sessionResumption"], {})
        self.assertEqual(
            build_setup("m", "en", False, resumption_handle="h1")[
                "sessionResumption"
            ],
            {"handle": "h1"},
        )


class ServerLifecycleMessageTests(unittest.TestCase):
    def test_go_away_marks_connection_for_rotation(self):
        client = GeminiClient()
        statuses = []
        client.status.connect(lambda sid, kind, msg: statuses.append(kind))
        asyncio.run(client._handle_root(7, {"goAway": {"timeLeft": "50s"}}))
        self.assertTrue(client._go_away)
        self.assertEqual(statuses, ["connecting"])

    def test_resumption_update_stores_only_resumable_handles(self):
        client = GeminiClient()
        asyncio.run(
            client._handle_root(
                7,
                {"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}},
            )
        )
        self.assertEqual(client._resume_handle, "h1")
        asyncio.run(
            client._handle_root(
                7,
                {"sessionResumptionUpdate": {"newHandle": "", "resumable": False}},
            )
        )
        self.assertEqual(client._resume_handle, "h1")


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

    def test_close_after_go_away_or_long_session_is_retried(self):
        # 1008 before setup (e.g. bad API key) still stops.
        self.assertFalse(_should_reconnect_after_close(1008, False, None))
        self.assertFalse(_should_reconnect_after_close(1007, False, 5.0))
        self.assertTrue(_should_reconnect_after_close(1008, True, 5.0))
        self.assertTrue(
            _should_reconnect_after_close(
                1008, False, LONG_LIVED_CONNECTION_SEC
            )
        )
        self.assertTrue(_should_reconnect_after_close(1011, False, None))

    def test_backoff_resets_only_after_a_stable_connection(self):
        self.assertFalse(_should_reset_reconnect_backoff(False, 60.0))
        self.assertFalse(_should_reset_reconnect_backoff(True, 9.99))
        self.assertTrue(_should_reset_reconnect_backoff(True, 10.0))


if __name__ == "__main__":
    unittest.main()

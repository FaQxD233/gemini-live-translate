import asyncio
import os
import time
import types
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from main import LiveBuddyApp
from settings import AppSettings
from wasapi_process_loopback import (
    ProcessLoopbackCapability,
    ProcessLoopbackUnavailable,
)


class QueuedRestartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_start_waits_for_previous_worker_then_restarts(self):
        settings = AppSettings(api_key="test-key", audio_source="system")
        with patch("main.AppSettings.load", return_value=settings):
            controller = LiveBuddyApp()

        async def slow_to_cancel(self, session_id):
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                # Keep the worker alive long enough to exercise the queued
                # start path deterministically.
                await asyncio.sleep(0.1)
                raise

        controller.client._main = types.MethodType(
            slow_to_cancel, controller.client
        )
        try:
            controller.start()
            self._wait_until(lambda: controller.client._main_task is not None)
            self.assertEqual(controller._active_client_session_id, 1)

            controller.stop()
            controller.start()
            self.assertTrue(controller._pending_start)
            self.assertTrue(controller.is_running)

            self._wait_until(
                lambda: controller._active_client_session_id == 2
            )
            self.assertFalse(controller._pending_start)
        finally:
            controller.stop()
            self._wait_until(lambda: not controller.client.is_stopping())
            controller.hud.close()

    @classmethod
    def _wait_until(cls, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() >= deadline:
                raise AssertionError("condition was not reached before timeout")
            cls.qt_app.processEvents()
            time.sleep(0.01)
        cls.qt_app.processEvents()


class PlaybackExclusionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_old_windows_keeps_session_running_with_safe_playback_disabled(self):
        settings = AppSettings(
            api_key="test-key",
            audio_source="system",
            echo_target_language=True,
        )
        capability = ProcessLoopbackCapability(
            False, "requires build 19041", 18363
        )
        with (
            patch("main.AppSettings.load", return_value=settings),
            patch(
                "main.get_process_loopback_capability",
                return_value=capability,
            ),
        ):
            controller = LiveBuddyApp()
            with patch.object(controller.client, "start", return_value=1):
                controller.start()
        try:
            self.assertTrue(controller.is_running)
            self.assertFalse(controller.client._echo)
            self.assertFalse(controller._session_echo_enabled)
            self.assertFalse(controller._requires_process_exclusion)
        finally:
            controller.stop()
            controller.hud.close()

    def test_supported_system_starts_player_only_after_excluding_capture(self):
        settings = AppSettings(
            api_key="test-key",
            audio_source="system",
            echo_target_language=True,
        )
        capability = ProcessLoopbackCapability(True, windows_build=19041)
        events = []
        capture = MagicMock()
        capture.start.side_effect = lambda: events.append("capture")
        player = MagicMock()
        player.start.side_effect = lambda: events.append("player")
        with (
            patch("main.AppSettings.load", return_value=settings),
            patch(
                "main.get_process_loopback_capability",
                return_value=capability,
            ),
            patch("main.AudioCapture", return_value=capture) as capture_type,
            patch("main.AudioPlayer", return_value=player),
        ):
            controller = LiveBuddyApp()
            with patch.object(controller.client, "start", return_value=1):
                controller.start()
            controller._on_connected(1)
        try:
            self.assertEqual(events, ["capture", "player"])
            self.assertTrue(
                capture_type.call_args.kwargs["exclude_own_process"]
            )
        finally:
            controller.stop()
            controller.hud.close()

    def test_activation_failure_falls_back_without_starting_playback(self):
        settings = AppSettings(
            api_key="test-key",
            audio_source="system",
            echo_target_language=True,
        )
        capability = ProcessLoopbackCapability(True, windows_build=19041)
        native_capture = MagicMock()
        native_capture.start.side_effect = ProcessLoopbackUnavailable(
            "activation failed"
        )
        endpoint_capture = MagicMock()
        with (
            patch("main.AppSettings.load", return_value=settings),
            patch(
                "main.get_process_loopback_capability",
                return_value=capability,
            ),
            patch(
                "main.AudioCapture",
                side_effect=[native_capture, endpoint_capture],
            ) as capture_type,
            patch("main.AudioPlayer") as player_type,
            patch("main.QMessageBox.warning") as warning,
        ):
            controller = LiveBuddyApp()
            with patch.object(controller.client, "start", return_value=1):
                controller.start()
            controller._on_connected(1)
        try:
            self.assertIs(controller.capture, endpoint_capture)
            self.assertEqual(capture_type.call_count, 2)
            endpoint_capture.start.assert_called_once_with()
            player_type.assert_not_called()
            warning.assert_called_once()
        finally:
            controller.stop()
            controller.hud.close()


if __name__ == "__main__":
    unittest.main()

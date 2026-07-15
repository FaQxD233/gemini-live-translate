import asyncio
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from settings import AppSettings
from settings_window import SettingsDialog, _do_test_connection
from wasapi_process_loopback import ProcessLoopbackCapability


class _FakeWebSocket:
    def __init__(self, messages):
        self._messages = list(messages)
        self.sent = []

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def recv(self):
        if not self._messages:
            raise RuntimeError("fake socket exhausted")
        return self._messages.pop(0)


class _FakeConnectContext:
    def __init__(self, messages):
        self.websocket = _FakeWebSocket(messages)

    async def __aenter__(self):
        return self.websocket

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class ConnectionTestHandshakeTests(unittest.TestCase):
    def test_ignores_unknown_message_until_setup_completes(self):
        context = _FakeConnectContext(
            ['{}', '{"setupComplete": {}}']
        )
        with patch("settings_window.websockets.connect", return_value=context):
            result = asyncio.run(
                _do_test_connection("key", "https://proxy.example", "model")
            )
        self.assertEqual(result, (True, "OK"))

    def test_unknown_message_is_not_reported_as_success(self):
        context = _FakeConnectContext(
            ['{}', '{"error": {"message": "bad model"}}']
        )
        with patch("settings_window.websockets.connect", return_value=context):
            result = asyncio.run(
                _do_test_connection("key", "https://proxy.example", "model")
            )
        self.assertEqual(result, (False, "bad model"))


class EchoCapabilityUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_old_windows_disables_only_system_audio_playback(self):
        capability = ProcessLoopbackCapability(
            False, "requires build 19041", 18363
        )
        with patch(
            "settings_window.get_process_loopback_capability",
            return_value=capability,
        ):
            dialog = SettingsDialog(
                AppSettings(audio_source="system", echo_target_language=True)
            )
        try:
            self.assertFalse(dialog.echo_check.isEnabled())
            self.assertTrue(dialog.echo_check.isChecked())
            dialog.source_combo.setCurrentIndex(
                dialog.source_combo.findData("mic")
            )
            self.assertTrue(dialog.echo_check.isEnabled())
        finally:
            dialog.close()

    def test_supported_windows_describes_native_process_exclusion(self):
        capability = ProcessLoopbackCapability(True, windows_build=19041)
        with patch(
            "settings_window.get_process_loopback_capability",
            return_value=capability,
        ):
            dialog = SettingsDialog(AppSettings(audio_source="system"))
        try:
            self.assertTrue(dialog.echo_check.isEnabled())
            self.assertTrue(dialog.echo_check.toolTip())
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()

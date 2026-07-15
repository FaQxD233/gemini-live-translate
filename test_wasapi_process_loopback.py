import ctypes
import unittest
from unittest.mock import Mock, patch

import wasapi_process_loopback as loopback


class CapabilityTests(unittest.TestCase):
    @patch.object(loopback, "_load_activation_function")
    @patch.object(loopback, "_windows_build_number", return_value=19041)
    def test_windows_10_2004_is_a_supported_candidate(
        self, _build_number, load_activation
    ):
        capability = loopback.get_process_loopback_capability()
        self.assertTrue(capability.available)
        self.assertEqual(capability.windows_build, 19041)
        load_activation.assert_called_once_with()

    @patch.object(loopback, "_load_activation_function")
    @patch.object(loopback, "_windows_build_number", return_value=18363)
    def test_older_windows_stays_runnable_but_feature_is_unavailable(
        self, _build_number, load_activation
    ):
        capability = loopback.get_process_loopback_capability()
        self.assertFalse(capability.available)
        self.assertIn("19041", capability.reason)
        load_activation.assert_not_called()

    @patch.object(
        loopback,
        "_load_activation_function",
        side_effect=loopback.ProcessLoopbackUnavailable("missing export"),
    )
    @patch.object(loopback, "_windows_build_number", return_value=22621)
    def test_missing_api_export_is_a_clean_unavailable_result(
        self, _build_number, _load_activation
    ):
        capability = loopback.get_process_loopback_capability()
        self.assertFalse(capability.available)
        self.assertEqual(capability.reason, "missing export")


class NativeStructureTests(unittest.TestCase):
    def test_windows_abi_structure_sizes(self):
        self.assertEqual(
            ctypes.sizeof(loopback._AUDIOCLIENT_ACTIVATION_PARAMS), 12
        )
        self.assertEqual(ctypes.sizeof(loopback._WAVEFORMATEX), 18)
        expected_propvariant_size = 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16
        self.assertEqual(
            ctypes.sizeof(loopback._PROPVARIANT), expected_propvariant_size
        )

    def test_process_loopback_mode_is_exclude_tree(self):
        params = loopback._make_activation_params(1234)
        self.assertEqual(
            params.ActivationType,
            loopback._AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK,
        )
        self.assertEqual(params.ProcessLoopbackParams.TargetProcessId, 1234)
        self.assertEqual(params.ProcessLoopbackParams.ProcessLoopbackMode, 1)


class StartupFailureTests(unittest.TestCase):
    @patch.object(
        loopback,
        "_activate_process_loopback",
        side_effect=loopback.ProcessLoopbackUnavailable("not supported"),
    )
    @patch.object(loopback, "_initialize_com_mta", return_value=False)
    def test_async_worker_reports_activation_failure_to_caller(
        self, _initialize_com, _activate
    ):
        capture = loopback.ProcessLoopbackCapture(Mock())
        with self.assertRaisesRegex(
            loopback.ProcessLoopbackUnavailable, "not supported"
        ):
            capture.start(timeout=1.0)
        capture.stop()


if __name__ == "__main__":
    unittest.main()

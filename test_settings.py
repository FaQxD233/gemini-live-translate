import unittest

from settings import DEFAULT_API_BASE, AppSettings, normalize_api_base


class ApiBaseNormalizationTests(unittest.TestCase):
    def test_official_rest_url_uses_live_api_base(self):
        rest_url = (
            "https://generativelanguage.googleapis.com/"
            "v1beta/models/gemini-flash-latest:generateContent"
        )
        self.assertEqual(normalize_api_base(rest_url), DEFAULT_API_BASE)
        self.assertEqual(AppSettings(api_base=rest_url).api_base, DEFAULT_API_BASE)


class LatestSentenceSettingsTests(unittest.TestCase):
    def test_latest_sentence_count_is_clamped_to_supported_range(self):
        self.assertEqual(AppSettings(latest_sentence_count=0).latest_sentence_count, 1)
        self.assertEqual(AppSettings(latest_sentence_count=99).latest_sentence_count, 10)


class EchoSafetySettingsTests(unittest.TestCase):
    def test_system_loopback_keeps_translated_audio_playback_enabled(self):
        settings = AppSettings(
            audio_source="system", echo_target_language=True
        )
        self.assertTrue(settings.echo_target_language)

    def test_microphone_keeps_translated_audio_playback_enabled(self):
        settings = AppSettings(audio_source="mic", echo_target_language=True)
        self.assertTrue(settings.echo_target_language)


if __name__ == "__main__":
    unittest.main()

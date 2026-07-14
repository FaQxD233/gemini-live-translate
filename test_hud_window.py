import unittest

from hud_window import _latest_sentences


class LatestSentencesTests(unittest.TestCase):
    def test_keeps_only_latest_completed_sentence(self):
        self.assertEqual(_latest_sentences("第一句。第二句！", 1), "第二句！")

    def test_keeps_latest_in_progress_sentence(self):
        self.assertEqual(_latest_sentences("第一句。第二句还没说完", 1), "第二句还没说完")

    def test_keeps_requested_sentence_count(self):
        self.assertEqual(_latest_sentences("One. Two. Three.", 2), "Two. Three.")

    def test_does_not_split_decimal_points(self):
        self.assertEqual(_latest_sentences("价格是 3.5 美元。下一句", 1), "下一句")


if __name__ == "__main__":
    unittest.main()

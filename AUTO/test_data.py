import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data


class TestAutoPipeline(unittest.TestCase):
    def test_classify_answer_type(self):
        self.assertEqual(data.classify_answer_type("True"), "Boolean")
        self.assertEqual(data.classify_answer_type("false"), "Boolean")
        self.assertEqual(data.classify_answer_type("TRS-80"), "Acronym/Identifier")
        self.assertEqual(data.classify_answer_type("Cheetah"), "Single Term")
        self.assertEqual(data.classify_answer_type("Santa Clara"), "Multi-Word Phrase")

    @patch("data.fetch_dictionary_note", return_value="Dict (noun): Sample note.")
    def test_validate_items_cleans_and_deduplicates(self, mock_dict):
        raw = [
            {
                "question": "Which fast memory stores &quot;hot&quot; data?",
                "correct_answer": "  Cache  ",
                "difficulty": "easy",
            },
            {
                "question": "which fast memory stores &quot;hot&quot; data?",
                "correct_answer": "Cache",
                "difficulty": "easy",
            },
            {
                "question": "Invalid empty answer",
                "correct_answer": "   ",
                "difficulty": "medium",
            },
        ]
        items = data.validate_items(raw)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["prompt"], 'Which fast memory stores "hot" data?')
        self.assertEqual(items[0]["answer"], "Cache")
        self.assertEqual(items[0]["answer_type"], "Single Term")
        self.assertEqual(items[0]["answer_word_count"], 1)
        self.assertIn("Dict (noun): Sample note.", items[0]["context"])
        mock_dict.assert_called_once_with("Cache")

    def test_build_html_digest_contains_puzzle_and_rows(self):
        items = [
            {
                "prompt": "Which SQL keyword fetches rows?",
                "answer": "SELECT",
                "question_word_count": 5,
                "answer_word_count": 1,
                "context": "Diff: easy | Type: Acronym/Identifier",
            }
        ]
        html_out = data.build_html_digest("CS Daily Flashcard Digest", 7, items)
        self.assertIn("Puzzle #7", html_out)
        self.assertIn("Which SQL keyword fetches rows?", html_out)
        self.assertIn("SELECT", html_out)


if __name__ == "__main__":
    unittest.main()
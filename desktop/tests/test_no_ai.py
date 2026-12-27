"""Recap Journal has no AI in it: no model, no AI service, no API key.

The paid "Read screenshot" (which sent a picture to an AI model with your own key) was removed. Prices and times
are read from screenshots on this PC with Tesseract (price_reader.py, time_reader.py), and the Assistant (ask.py)
works out its answers itself. This fails if any of it comes back.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_no_ai.py" -v
"""
import re
import unittest
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
ROOT = DESKTOP.parent
# Names of AI libraries and services, and the shape of their keys
WORDS = re.compile(r"anthropic|claude|openai|ollama|gemini|mistral|huggingface|transformers|llama|sk-ant|api[_ -]?key",
                   re.I)


def app_files() -> list[Path]:
    """What new people get: the app and how it is built (not the tests, not the phone app)."""
    return [*DESKTOP.glob("*.py"), DESKTOP / "requirements.txt", *(ROOT / "tools").glob("*.py")]


class NoAI(unittest.TestCase):
    def test_no_ai_in_the_app(self):
        found = [f"{path.relative_to(ROOT)}:{n}: {line.strip()}" for path in app_files() if path.exists()
                 for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if WORDS.search(line)]
        self.assertEqual(found, [])

    def test_the_removed_files_are_gone(self):
        for name in ("vision_read.py", "paid_reads_view.py", "claude_key.py", "claude_key_view.py"):
            self.assertFalse((DESKTOP / name).exists(), name)


if __name__ == "__main__":
    unittest.main()

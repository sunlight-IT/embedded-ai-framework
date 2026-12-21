import sys
import tempfile
import unittest
from pathlib import Path


TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL_ROOT))

import rtt


def make_config(root_path: Path) -> dict:
    return {
        "paths": {"project_root": str(root_path)},
        "rtt": {
            "log_file": "rtt_log.txt",
            "capture": {
                "enabled": True,
                "keywords": ["error", "Error", "FAIL"],
                "capture_file": "rtt_match.txt",
            },
        },
    }


class LineBufferTests(unittest.TestCase):
    def test_splits_complete_lines_and_keeps_leftover(self):
        buffer = rtt.LineBuffer()
        self.assertEqual(buffer.feed(b"alpha\n"), [b"alpha\n"])
        self.assertEqual(buffer.feed(b"beta_gamma"), [])
        self.assertEqual(buffer.feed(b"\ndelta\n"), [b"beta_gamma\n", b"delta\n"])

    def test_line_split_across_multiple_chunks(self):
        buffer = rtt.LineBuffer()
        self.assertEqual(buffer.feed(b"hello w"), [])
        self.assertEqual(buffer.feed(b"orld\nnext l"), [b"hello world\n"])
        self.assertEqual(buffer.feed(b"ine\n"), [b"next line\n"])

    def test_flush_returns_leftover(self):
        buffer = rtt.LineBuffer()
        buffer.feed(b"incomplete")
        self.assertEqual(buffer.flush(), b"incomplete")
        self.assertEqual(buffer.flush(), b"")


class KeywordCaptureTests(unittest.TestCase):
    def test_case_sensitive_exact_substring_match_writes_whole_line(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            capture_path = Path(temp_dir) / "rtt_match.txt"
            cap = rtt.KeywordCapture(["ERROR", "ok"], capture_path)

            cap.feed_line(b"[1] ERROR occurred\n")       # 命中 ERROR
            cap.feed_line(b"[2] error occurred\n")       # 区分大小写，未命中
            cap.feed_line(b"[3] this is okay\n")         # 命中 ok（子串）
            cap.feed_line(b"[4] fine\n")                 # 未命中

            self.assertEqual(cap.match_count, 2)
            written = capture_path.read_bytes()
            self.assertEqual(written, b"[1] ERROR occurred\n[3] this is okay\n")

    def test_disabled_without_keywords(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cap = rtt.KeywordCapture([], Path(temp_dir) / "rtt_match.txt")
            self.assertFalse(cap.enabled)
            cap.feed_line(b"ERROR\n")
            self.assertEqual(cap.match_count, 0)

    def test_feeding_binary_safe_line_uses_replace_decode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cap = rtt.KeywordCapture(["tid"], Path(temp_dir) / "rtt_match.txt")
            cap.feed_line(b"\xff\xfe tid here\n")
            self.assertEqual(cap.match_count, 1)


class BuildCaptureTests(unittest.TestCase):
    def test_enabled_config_returns_capture(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = make_config(Path(temp_dir))
            cap = rtt.build_capture(config, None)
            self.assertIsNotNone(cap)
            self.assertEqual(cap.capture_path, Path(temp_dir).resolve() / "rtt_match.txt")

    def test_cli_keywords_merge_with_config(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = make_config(Path(temp_dir))
            cap = rtt.build_capture(config, ["extra"])
            self.assertEqual(set(cap.keywords), {"error", "Error", "FAIL", "extra"})

    def test_disabled_config_returns_none(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = make_config(Path(temp_dir))
            config["rtt"]["capture"]["enabled"] = False
            self.assertIsNone(rtt.build_capture(config, ["x"]))

    def test_no_keywords_returns_none(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = make_config(Path(temp_dir))
            config["rtt"]["capture"]["keywords"] = []
            self.assertIsNone(rtt.build_capture(config, None))


if __name__ == "__main__":
    unittest.main()
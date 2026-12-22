import tempfile
import threading
import time
import unittest
from pathlib import Path

import prompt_test_dialog


class PromptTestDialogHelpers(unittest.TestCase):
    def test_worker_limit_clamps_to_selected_rows(self):
        self.assertEqual(prompt_test_dialog._worker_limit("3", 10), 3)
        self.assertEqual(prompt_test_dialog._worker_limit("0", 10), 1)
        self.assertEqual(prompt_test_dialog._worker_limit("99", 4), 4)
        self.assertEqual(prompt_test_dialog._worker_limit("bad", 5), 3)
        self.assertEqual(prompt_test_dialog._worker_limit("2", 0), 1)

    def test_run_uses_bounded_concurrency(self):
        dialog = object.__new__(prompt_test_dialog.PromptTestDialog)
        dialog.rows = [{"item": str(index)} for index in range(6)]
        dialog._post = lambda *_args: None
        lock = threading.Lock()
        active = 0
        peak = 0
        completed = 0

        def fake_run_one(_row, _batch):
            nonlocal active, peak, completed
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
                completed += 1

        dialog._run_one = fake_run_one
        dialog._run({"workers": 2})

        self.assertEqual(peak, 2)
        self.assertEqual(completed, 6)


if __name__ == "__main__":
    unittest.main()

class SampleValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.dialog = object.__new__(prompt_test_dialog.PromptTestDialog)

    def tearDown(self):
        self.temp.cleanup()

    def test_complete_html_has_no_problem(self):
        path = self.root / "ok.html"
        path.write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
        self.assertEqual(self.dialog._sample_problem(path), "")

    def test_missing_or_empty_file_is_reported(self):
        self.assertIn("没有生成文件", self.dialog._sample_problem(self.root / "none.html"))
        empty = self.root / "empty.html"
        empty.write_text("", encoding="utf-8")
        self.assertIn("空文件", self.dialog._sample_problem(empty))

    def test_truncated_or_duplicated_html_is_reported(self):
        truncated = self.root / "truncated.html"
        truncated.write_text("<html><body>half", encoding="utf-8")
        self.assertIn("</html>", self.dialog._sample_problem(truncated))
        trailing = self.root / "trailing.html"
        trailing.write_text("<html></html><use href='#x'/>", encoding="utf-8")
        self.assertIn("结束后", self.dialog._sample_problem(trailing))
        twice = self.root / "twice.html"
        twice.write_text("<html></html><html></html>", encoding="utf-8")
        self.assertIn("多个", self.dialog._sample_problem(twice))

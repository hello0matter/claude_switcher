import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "codex_versions"


class SyncEffortTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "state_5.sqlite"
        connection = sqlite3.connect(self.db)
        with connection:
            connection.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT NOT NULL, archived INTEGER NOT NULL, reasoning_effort TEXT)"
            )
            connection.executemany(
                "INSERT INTO threads VALUES (?, ?, 0, ?)",
                [
                    ("a" * 36, r"D:\work\one", "low"),
                    ("b" * 36, r"\\?\D:\work\one", "low"),
                    ("c" * 36, r"D:\work\two", "low"),
                ],
            )
        connection.close()

    def tearDown(self):
        self.temp.cleanup()

    def run_helper(self, *args):
        return subprocess.run(
            ["python", str(ROOT / "sync_effort.py"), "--db", str(self.db), *args],
            capture_output=True,
            check=False,
        ).returncode

    def efforts(self):
        connection = sqlite3.connect(self.db)
        try:
            return dict(connection.execute("SELECT id, reasoning_effort FROM threads"))
        finally:
            connection.close()

    def test_updates_both_cwd_forms_in_one_project(self):
        code = self.run_helper("--cwd", r"D:\work\one", "--effort", "medium")
        self.assertEqual(code, 0)
        values = self.efforts()
        self.assertEqual(values["a" * 36], "medium")
        self.assertEqual(values["b" * 36], "medium")
        self.assertEqual(values["c" * 36], "low")

    def test_updates_one_explicit_thread(self):
        code = self.run_helper("--thread", "c" * 36, "--effort", "high")
        self.assertEqual(code, 0)
        values = self.efforts()
        self.assertEqual(values["c" * 36], "high")
        self.assertEqual(values["a" * 36], "low")

    def test_rejects_invalid_effort(self):
        code = self.run_helper(self.db, "--cwd", r"D:\work\one", 'high"; drop table threads; --')
        self.assertNotEqual(code, 0)
        self.assertEqual(self.efforts()["a" * 36], "low")

    def test_check_reports_rows_that_still_have_old_effort(self):
        self.assertEqual(self.run_helper("--cwd", r"D:\work\one", "--effort", "medium", "--check"), 1)
        self.run_helper("--cwd", r"D:\work\one", "--effort", "medium")
        self.assertEqual(self.run_helper("--cwd", r"D:\work\one", "--effort", "medium", "--check"), 0)
        self.assertEqual(self.run_helper("--thread", "c" * 36, "--effort", "high", "--check"), 1)

    def test_archived_threads_are_left_alone(self):
        connection = sqlite3.connect(self.db)
        with connection:
            connection.execute("UPDATE threads SET archived = 1 WHERE id = ?", ("b" * 36,))
        connection.close()
        self.run_helper("--cwd", r"D:\work\one", "--effort", "medium")
        self.assertEqual(self.efforts()["b" * 36], "low")


class SwitcherModuleTests(unittest.TestCase):
    def test_module_parses_and_exports_entry_points(self):
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            self.skipTest("PowerShell is not installed")
        module = ROOT / "CodexSwitcher.psm1"
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-Command",
                "$t = $null; $e = $null; "
                f"[void][System.Management.Automation.Language.Parser]::ParseFile('{module}', [ref]$t, [ref]$e); "
                "$e.Count",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.stdout.strip(), "0", result.stderr)
        text = module.read_text(encoding="utf-8")
        self.assertIn("function codex {", text)
        self.assertIn("Sync-SessionEffort -ThreadId $syncThread -Effort $syncEffort", text)
        self.assertIn("Repair-CodexEffort", text)
        self.assertIn("} finally {", text)
        self.assertIn("Test-PendingEffort -Effort $syncEffort", text)
        self.assertIn("Mode = 'meta'", text)


if __name__ == "__main__":
    unittest.main()

import shutil
import sqlite3
import subprocess
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "codex_versions"

_SPEC = importlib.util.spec_from_file_location("sync_effort", ROOT / "sync_effort.py")
sync_effort = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sync_effort)


class SyncEffortTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "state_5.sqlite"
        connection = sqlite3.connect(self.db)
        with connection:
            connection.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT NOT NULL, archived INTEGER NOT NULL, reasoning_effort TEXT)"
            )
            connection.executemany(
                "INSERT INTO threads VALUES (?, '', ?, 0, ?)",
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
        code = self.run_helper("--cwd", r"D:\work\one", "--effort", 'high"; drop table threads; --')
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


class RolloutEffortTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.rollout = self.root / "rollout-test.jsonl"
        lines = [
            {"type": "turn_context", "payload": {"effort": "low", "reasoning_effort": "low"}},
            {"type": "event_msg", "payload": {"type": "thread_settings_applied",
             "thread_settings": {"reasoning_effort": "low", "model": "m"}}},
            {"type": "other", "payload": {"effortLevel": "low"}},
            {"type": "no_effort", "payload": {"text": "low"}},
        ]
        self.rollout.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_rewrites_every_effort_field_and_leaves_plain_text(self):
        hits, changed = sync_effort.rewrite_rollout(self.rollout, "medium")
        self.assertGreater(hits, 0)
        self.assertGreater(changed, 0)
        values = [json.loads(line) for line in self.rollout.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(values[0]["payload"]["effort"], "medium")
        self.assertEqual(values[0]["payload"]["reasoning_effort"], "medium")
        self.assertEqual(values[1]["payload"]["thread_settings"]["reasoning_effort"], "medium")
        self.assertEqual(values[2]["payload"]["effortLevel"], "medium")
        self.assertEqual(values[3]["payload"]["text"], "low")

    def test_dry_run_does_not_change_file(self):
        before = self.rollout.read_text(encoding="utf-8")
        hits, changed = sync_effort.rewrite_rollout(self.rollout, "high", dry_run=True)
        self.assertGreater(hits, 0)
        self.assertGreater(changed, 0)
        self.assertEqual(self.rollout.read_text(encoding="utf-8"), before)

    def test_second_rewrite_is_a_no_op(self):
        sync_effort.rewrite_rollout(self.rollout, "high")
        _hits, changed = sync_effort.rewrite_rollout(self.rollout, "high")
        self.assertEqual(changed, 0)


class EffortResolutionTests(unittest.TestCase):
    CACHE = {
        "models": [
            {"slug": "deepseek-v4.1-flash",
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "max"}]},
            {"slug": "gpt-5.6-sol",
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}]},
        ]
    }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cache = self.root / "models_cache.json"
        self.cache.write_text(json.dumps(self.CACHE), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_catalog_builder_adds_medium_before_high(self):
        output = self.root / "catalog.json"
        result = sync_effort.build_medium_catalog(self.cache, output)
        self.assertEqual(result, output)
        data = json.loads(output.read_text(encoding="utf-8"))
        levels = {
            entry["slug"]: [item["effort"] for item in entry["supported_reasoning_levels"]]
            for entry in data["models"]
        }
        self.assertEqual(
            levels["deepseek-v4.1-flash"], ["low", "medium", "high", "max"]
        )
        self.assertEqual(levels["gpt-5.6-sol"], ["low", "medium", "high"])

    def test_builder_is_noop_when_medium_already_present(self):
        only_medium = self.root / "only.json"
        only_medium.write_text(json.dumps({
            "models": [{"slug": "x", "supported_reasoning_levels": [{"effort": "medium"}]}]
        }), encoding="utf-8")
        self.assertIsNone(sync_effort.build_medium_catalog(only_medium, self.root / "out.json"))

    def test_supported_efforts_reads_catalog(self):
        self.assertEqual(
            sync_effort.supported_efforts("deepseek-v4.1-flash", self.cache),
            ["low", "high", "max"],
        )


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
        self.assertIn("Get-RunningThreads", text)
        self.assertIn("Get-MediumCatalogPath", text)
        self.assertIn("model_catalog_json", text)
        self.assertIn("--exclude", text)
        self.assertIn("Mode = 'meta'", text)


if __name__ == "__main__":
    unittest.main()

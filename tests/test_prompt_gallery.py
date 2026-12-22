import tempfile
import unittest
import urllib.request
from datetime import datetime
from pathlib import Path

import prompt_gallery


class PromptGalleryTests(unittest.TestCase):
    def test_samples_go_into_a_day_folder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = prompt_gallery.allocate_prompt_output(
                temp_dir,
                {
                    "name": "小米 Mimo pro",
                    "base_url": "https://api.xiaomimimo.com/v1",
                    "model": "mimo-v2.6-pro",
                    "reasoning_effort": "medium",
                    "wire_api": "responses",
                },
                datetime(2026, 10, 23, 15, 30, 45),
            )
        self.assertEqual(path.parent.name, "2026-10-23")
        self.assertTrue(path.name.startswith("20261023-153045_xiaomimimo.com_"))

    def test_galleries_group_sites_and_keep_outer_scroll(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            day = root / "2026-10-23"
            day.mkdir()
            (day / "20261023-153045_xiaomimimo.com_mimo_medium_responses.html").write_text(
                "<html><body>pelican</body></html>", encoding="utf-8"
            )
            (day / "20261023-153112_okai.la_gpt_high_responses.html").write_text(
                "<html><body>other</body></html>", encoding="utf-8"
            )
            (root / "old.html").write_text("<html></html>", encoding="utf-8")
            page = prompt_gallery.refresh_galleries(root)
            global_html = page.read_text(encoding="utf-8")
            day_html = (day / "index.html").read_text(encoding="utf-8")

        self.assertIn("xiaomimimo.com", global_html)
        self.assertIn("okai.la", global_html)
        self.assertIn('src="2026-10-23/20261023-153045_xiaomimimo.com_mimo_medium_responses.html"', global_html)
        self.assertIn("未按天归档", global_html)
        self.assertIn('class="track"', global_html)
        self.assertIn("鹈鹕", global_html)
        self.assertIn("--card-w: 220px", global_html)
        self.assertIn('id="size"', global_html)
        self.assertIn('data-host=""', global_html)
        self.assertIn("预览大小", global_html)
        self.assertIn('src="20261023-153045_xiaomimimo.com_mimo_medium_responses.html"', day_html)
        self.assertIn("../index.html", day_html)
        self.assertNotIn("old.html", day_html)
        self.assertIn("2026-10-23 15:30:45", global_html)
        self.assertNotIn("20261023-153045<", global_html)
        self.assertEqual(prompt_gallery.readable_time("20261023-153045"), "2026-10-23 15:30:45")
        self.assertEqual(prompt_gallery.readable_time("not-a-stamp"), "not-a-stamp")
        parsed = prompt_gallery.parse_sample_name(
            "20261023-153045_xiaomimimo.com_mimo-v2.6-pro_medium_responses.html"
        )
        self.assertEqual(parsed["host"], "xiaomimimo.com")
        self.assertEqual(parsed["time"], "2026-10-23 15:30:45")
        self.assertEqual(parsed["model"], "mimo-v2.6-pro")

    def test_sample_route_name_comes_from_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            day = root / "2026-10-23"
            day.mkdir()
            sample = day / "20261023-153045_xiaomimimo.com_mimo_medium_responses.html"
            sample.write_text("<html></html>", encoding="utf-8")
            prompt_gallery.record_sample_route(sample, {"name": "小米 Mimo pro"})
            page = prompt_gallery.refresh_galleries(root)
            html = page.read_text(encoding="utf-8")
        self.assertIn("小米 Mimo pro", html)
        self.assertIn("名称", html)
        self.assertIn("data-host=\"xiaomimimo.com\"", html)

    def test_served_gallery_rereads_the_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            day = root / "2026-10-23"
            day.mkdir()
            (day / "20261023-153045_xiaomimimo.com_mimo_medium_responses.html").write_text(
                "<html><body>first</body></html>", encoding="utf-8"
            )
            url = prompt_gallery.serve_gallery(root)
            try:
                with urllib.request.urlopen(url, timeout=5) as response:
                    first = response.read().decode("utf-8")
                new_name = "20261023-160000_okai.la_newmodel_high_responses.html"
                (day / new_name).write_text("<html><body>second</body></html>", encoding="utf-8")
                with urllib.request.urlopen(url + "?v=2", timeout=5) as response:
                    second = response.read().decode("utf-8")
            finally:
                prompt_gallery.shutdown_gallery_servers()
        self.assertNotIn(new_name, first)
        self.assertIn(new_name, second)
        self.assertIn('class="track"', second)


if __name__ == "__main__":
    unittest.main()

class BackfillTests(unittest.TestCase):
    def test_backfill_from_codex_logs_requires_same_host_and_model(self):
        import sqlite3
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import prompt_gallery
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            day = root / "2026-10-23"
            day.mkdir()
            (day / "20261023-153045_localhost_gpt-test_medium_responses.html").write_text(
                "<html></html>", encoding="utf-8"
            )
            (day / "20261023-153045_okai.la_gpt-test_medium_responses.html").write_text(
                "<html></html>", encoding="utf-8"
            )
            db = root / "logs.sqlite"
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE logs (ts INTEGER, feedback_log_body TEXT)")
            ts = datetime(2026, 10, 23, 15, 30, 45).timestamp()
            body = (
                'Configuring session: model=gpt-test; provider=ConfiguredModelProvider '
                '{ info: ModelProviderInfo { name: "cpa gpt-test", base_url: Some("http://localhost:8317/v1")'
            )
            c.execute("INSERT INTO logs VALUES (?, ?)", (int(ts), body))
            body2 = (
                'Configuring session: model=gpt-test; provider=ConfiguredModelProvider '
                '{ info: ModelProviderInfo { name: "okai gpt-test", base_url: Some("https://okai.la")'
            )
            c.execute("INSERT INTO logs VALUES (?, ?)", (int(ts), body2))
            c.commit()
            c.close()
            orig_home = Path.home
            try:
                prompt_gallery.Path.home = staticmethod(lambda: root)
                # database lives under ~/.codex/logs_2.sqlite
                xdg = root / ".codex"
                xdg.mkdir()
                db.rename(xdg / "logs_2.sqlite")
                mapping = prompt_gallery._route_names_from_codex_logs(day)
            finally:
                prompt_gallery.Path.home = orig_home
        self.assertEqual(
            mapping.get("20261023-153045_localhost_gpt-test_medium_responses.html"),
            "cpa gpt-test",
        )
        self.assertEqual(
            mapping.get("20261023-153045_okai.la_gpt-test_medium_responses.html"),
            "okai gpt-test",
        )

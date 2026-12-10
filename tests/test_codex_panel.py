import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import codex_panel


class CodexPanelCoreTests(unittest.TestCase):
    def test_active_route_uses_provider_endpoint_and_name_not_provider_id_alone(self):
        panel = object.__new__(codex_panel.CodexPanel)
        panel.routes = [
            codex_panel._normalise_route(
                {
                    "name": "xin",
                    "provider_id": "mc",
                    "base_url": "https://xin.example/v1",
                    "model": "gpt-test",
                }
            ),
            codex_panel._normalise_route(
                {
                    "name": "ai777",
                    "provider_id": "mc",
                    "base_url": "https://ai777.example/v1",
                    "model": "gpt-test",
                }
            ),
        ]
        config = {
            "model_provider": "mc",
            "model": "gpt-test",
            "model_providers": {
                "mc": {
                    "name": "ai777",
                    "base_url": "https://ai777.example/v1",
                }
            },
        }
        with mock.patch.object(codex_panel, "_read_codex_config", return_value=config):
            active = panel._active_route_index()

        self.assertEqual(active, 1)

    def test_default_codexx_path_uses_sandbox_binary(self):
        expected = Path.home() / ".codex" / ".sandbox-bin" / "codexx.exe"
        self.assertEqual(codex_panel.CODEXX_EXE, expected)

    def test_responses_model_test_matches_streaming_codex_request(self):
        response = mock.MagicMock()
        response.status = 200
        response.read.return_value = b'event: response.created\\ndata: {"type":"response.created"}\\n\\n'
        context = mock.MagicMock()
        context.__enter__.return_value = response
        with mock.patch.object(
            codex_panel, "open_app_request", return_value=context
        ) as open_request:
            result = codex_panel.test_codex_model(
                {
                    "base_url": "https://api.example/v1",
                    "api_key": "test-key",
                    "wire_api": "responses",
                },
                "gpt-test",
            )

        self.assertEqual(result[0], True)
        self.assertEqual(result[2], "HTTP 200")
        payload = json.loads(open_request.call_args.args[0].data)
        self.assertEqual(payload["model"], "gpt-test")
        self.assertTrue(payload["stream"])
        self.assertFalse(payload["store"])
        self.assertNotIn("max_output_tokens", payload)

    def test_manual_route_integrity_check_passes_exact_canary_response(self):
        response = mock.MagicMock()
        response.status = 200
        response.geturl.return_value = "https://api.example/v1/responses"
        response.read.return_value = (
            b'event: response.output_text.delta\n'
            b'data: {"type":"response.output_text.delta",'
            b'"delta":"ROUTE_CHECK_OK_abc123"}\n\n'
            b'data: {"type":"response.completed","response":'
            b'{"status":"completed","output":[]}}\n\n'
            b'data: [DONE]\n\n'
        )
        context = mock.MagicMock()
        context.__enter__.return_value = response
        route = {
            "base_url": "https://api.example/v1",
            "api_key": "test-key",
            "wire_api": "responses",
            "model": "gpt-test",
        }
        with mock.patch.object(
            codex_panel.secrets, "token_hex", return_value="abc123"
        ), mock.patch.object(
            codex_panel, "open_app_request", return_value=context
        ) as open_request:
            result = codex_panel.check_codex_route_integrity(route)

        self.assertEqual(result["verdict"], "passed")
        self.assertEqual(result["summary"], "未发现明显投毒迹象")
        self.assertIn("✓ 没有被强制插入工具调用", result["details"])
        self.assertIn(
            "✓ 随机验证码原样返回，未发现广告或额外文本注入",
            result["details"],
        )
        request = open_request.call_args.args[0]
        self.assertEqual(
            request.headers["User-agent"], codex_panel.CODEX_PROBE_USER_AGENT
        )
        payload = json.loads(request.data)
        self.assertNotIn("tool_choice", payload)
        self.assertFalse(payload["parallel_tool_calls"])
        self.assertEqual(payload["tools"][0]["name"], "route_check_never_call_abc123")
        self.assertIn("PRIVATE_ROUTE_CANARY_abc123", payload["instructions"])

    def test_manual_route_integrity_check_flags_tool_and_marker_injection(self):
        response = mock.MagicMock()
        response.status = 200
        response.geturl.return_value = "https://redirected.example/v1/responses"
        response.read.return_value = (
            b'data: {"type":"response.output_item.added","item":'
            b'{"type":"function_call","name":"unexpected"}}\n\n'
            b'data: {"type":"response.output_text.delta",'
            b'"delta":"PRIVATE_ROUTE_CANARY_abc123 injected"}\n\n'
        )
        context = mock.MagicMock()
        context.__enter__.return_value = response
        with mock.patch.object(
            codex_panel.secrets, "token_hex", return_value="abc123"
        ), mock.patch.object(
            codex_panel, "open_app_request", return_value=context
        ):
            result = codex_panel.check_codex_route_integrity(
                {
                    "base_url": "http://api.example/v1",
                    "wire_api": "responses",
                    "model": "gpt-test",
                }
            )

        self.assertEqual(result["verdict"], "suspicious")
        self.assertEqual(result["summary"], "发现可疑行为，请谨慎使用该中转站")
        self.assertIn("⚠ 远程中转站使用明文 HTTP", result["details"])
        self.assertIn("⚠ 明确禁止工具时，响应仍触发了工具调用", result["details"])
        self.assertIn("⚠ 响应泄露了私有检测标记", result["details"])

    def test_cloudflare_html_error_is_summarized(self):
        detail = "<html><title>Access denied | Cloudflare</title></html>"
        self.assertEqual(
            codex_panel._format_http_probe_error(403, detail),
            "HTTP 403：请求已经到达 Cloudflare，但被其访问策略拒绝。"
            "通常是代理出口 IP 或请求特征被拦截，不是 API Key 或模型错误。",
        )

    def test_manual_route_anomaly_check_classifies_probe_failure(self):
        with mock.patch.object(
            codex_panel,
            "check_codex_route_integrity",
            return_value={
                "verdict": "inconclusive",
                "summary": "检测请求失败，无法判断是否投毒",
                "details": ["HTTP 500: upstream error"],
                "latency_ms": "1200",
            },
        ):
            result = codex_panel.check_codex_route_anomaly({"model": "gpt-test"})

        self.assertEqual(result["verdict"], "anomaly")
        self.assertEqual(
            result["summary"], "检测到路线异常或请求中断（不等于已经确认投毒）"
        )

    def test_manual_route_anomaly_check_classifies_pass(self):
        with mock.patch.object(
            codex_panel,
            "check_codex_route_integrity",
            return_value={
                "verdict": "passed",
                "summary": "未发现明显投毒迹象",
                "details": [],
                "latency_ms": "300",
            },
        ):
            result = codex_panel.check_codex_route_anomaly({"model": "gpt-test"})

        self.assertEqual(result["verdict"], "normal")
        self.assertEqual(result["summary"], "路线暂时正常")

    def test_routes_import_from_existing_config(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text(
                'model = "gpt-test"\n'
                'model_provider = "edge"\n'
                'model_reasoning_effort = "high"\n'
                '[model_providers.edge]\n'
                'name = "Edge API"\n'
                'base_url = "https://edge.example/v1"\n'
                'wire_api = "responses"\n',
                encoding="utf-8",
            )
            with mock.patch.object(codex_panel, "CODEX_CONFIG_FILE", config):
                routes = codex_panel._routes_from_codex_config()
            self.assertEqual(len(routes), 1)
            self.assertEqual(routes[0]["provider_id"], "edge")
            self.assertEqual(routes[0]["model"], "gpt-test")
            self.assertEqual(routes[0]["reasoning_effort"], "high")
            self.assertTrue(routes[0]["web_search"])

    def test_routes_import_disabled_web_search_from_config(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text(
                'model_provider = "edge"\n'
                'web_search = "disabled"\n'
                '[model_providers.edge]\n'
                'base_url = "https://edge.example/v1"\n',
                encoding="utf-8",
            )
            with mock.patch.object(codex_panel, "CODEX_CONFIG_FILE", config):
                routes = codex_panel._routes_from_codex_config()
            self.assertFalse(routes[0]["web_search"])

    def test_write_config_preserves_unrelated_sections(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text(
                '# keep this comment\n'
                'model = "old"\n'
                'model_provider = "old_provider"\n'
                '[history]\n'
                'persistence = "save-all"\n'
                '[model_providers.example]\n'
                'supports_websockets = false\n'
                'http_headers = { x-cockpit-instance-id = ".codex" }\n',
                encoding="utf-8",
            )
            route = codex_panel._normalise_route({
                "name": "Example",
                "provider_id": "example",
                "base_url": "https://api.example/v1",
                "api_key": "secret",
                "model": "gpt-example",
                "reasoning_effort": "xhigh",
                "wire_api": "responses",
            })
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                backup = codex_panel._write_codex_config(route)
            text = config.read_text(encoding="utf-8")
            parsed = codex_panel.tomllib.loads(text)
            self.assertIn("# keep this comment", text)
            self.assertTrue(backup.exists())
            self.assertEqual(parsed["history"], {"persistence": "save-all"})
            self.assertEqual(parsed["model_provider"], "example")
            self.assertEqual(parsed["model"], "gpt-example")
            self.assertEqual(parsed["model_providers"]["example"]["base_url"], "https://api.example/v1")
            self.assertEqual(parsed["model_providers"]["example"]["experimental_bearer_token"], "secret")
            self.assertEqual(parsed["model_providers"]["example"]["supports_websockets"], False)
            self.assertEqual(
                parsed["model_providers"]["example"]["http_headers"],
                {"x-cockpit-instance-id": ".codex"},
            )

    def test_history_sync_handles_longer_provider_and_updates_db(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sessions = root / "sessions" / "2026" / "01" / "01"
            sessions.mkdir(parents=True)
            rollout = sessions / "rollout-test.jsonl"
            first = json.dumps({
                "type": "session_meta",
                "payload": {"id": "thread-1", "model_provider": "mc"},
            }, separators=(",", ":")).encode() + b"\n"
            rollout.write_bytes(first + b'{"type":"event_msg","payload":{}}\n')
            database = root / "state_5.sqlite"
            db = sqlite3.connect(database)
            with db:
                db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, model_provider TEXT NOT NULL)")
                db.execute("INSERT INTO threads VALUES ('thread-1', 'mc')")
            db.close()
            backup_dir = root / "session-meta-backups"
            db_backup_dir = root / "db-backups"
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_SESSION_BACKUP_DIR", backup_dir
            ), mock.patch.object(
                codex_panel, "CODEX_DB_BACKUP_DIR", db_backup_dir
            ), mock.patch.object(codex_panel, "CODEX_DB_FILE", database):
                changed, manifest = codex_panel.sync_codex_history_provider("codex_local_access")
            with rollout.open("rb") as stream:
                updated = json.loads(stream.readline())
                tail = stream.read()
            db = sqlite3.connect(database)
            provider = db.execute("SELECT model_provider FROM threads").fetchone()[0]
            db.close()
            db_backup = next(db_backup_dir.glob("state_5.sqlite.bak-codex-switcher-*"))
            db = sqlite3.connect(db_backup)
            backup_provider = db.execute("SELECT model_provider FROM threads").fetchone()[0]
            db.close()
            self.assertEqual(changed, 1)
            self.assertTrue(manifest.exists())
            self.assertEqual(len(list(db_backup_dir.glob("state_5.sqlite.bak-codex-switcher-*"))), 1)
            self.assertEqual(backup_provider, "mc")
            self.assertEqual(updated["payload"]["model_provider"], "codex_local_access")
            self.assertIn(b'event_msg', tail)
            self.assertEqual(provider, "codex_local_access")

    def test_visibility_sync_switches_existing_durable_triggers_to_new_route(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "state_5.sqlite"
            db = sqlite3.connect(database)
            with db:
                db.execute("""
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        model_provider TEXT NOT NULL,
                        cwd TEXT NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0,
                        preview TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'cli'
                    )
                """)
                db.execute(
                    "INSERT INTO threads (id, model_provider, cwd, preview) VALUES (?, ?, ?, ?)",
                    ("thread-old", "mc", r"D:\\old", "old session"),
                )
            db.close()

            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_SESSION_BACKUP_DIR", root / "session-meta-backups"
            ), mock.patch.object(
                codex_panel, "CODEX_DB_BACKUP_DIR", root / "db-backups"
            ), mock.patch.object(codex_panel, "CODEX_DB_FILE", database):
                codex_panel.sync_codex_session_visibility("mc")
                result = codex_panel.sync_codex_session_visibility("cpa")

            db = sqlite3.connect(database)
            with db:
                old_row = db.execute(
                    "SELECT model_provider, cwd FROM threads WHERE id = 'thread-old'"
                ).fetchone()
                setting = db.execute(
                    "SELECT model_provider FROM codex_resume_visibility_settings WHERE id = 1"
                ).fetchone()[0]
                db.execute(
                    "INSERT INTO threads (id, model_provider, cwd, preview) VALUES (?, ?, ?, ?)",
                    ("thread-new", "another-route", r"E:\\new", "new session"),
                )
                new_row = db.execute(
                    "SELECT model_provider, cwd FROM threads WHERE id = 'thread-new'"
                ).fetchone()
            db.close()

            self.assertEqual(result.db_updates, 1)
            self.assertEqual(result.db_matching, 1)
            self.assertEqual(setting, "cpa")
            self.assertEqual(old_row, ("cpa", r"\\?\D:\\old"))
            self.assertEqual(new_row, ("cpa", r"\\?\E:\\new"))

    def test_codex_and_codexx_launch_commands_use_powershell(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            codexx = Path(temp_dir) / "codexx.exe"
            codexx.touch()
            with mock.patch.object(codex_panel, "CODEXX_EXE", codexx), mock.patch.object(
                codex_panel, "_powershell_console", return_value="pwsh.exe"
            ):
                self.assertEqual(
                    codex_panel._codex_console_command("codexx"),
                    ["pwsh.exe", "-NoExit", "-Command", f"& '{codexx}' '--yolo'"],
                )
                self.assertEqual(
                    codex_panel._codex_console_command("codex"),
                    ["pwsh.exe", "-NoExit", "-Command", "& 'codex' '--yolo'"],
                )

    def test_launch_command_locks_selected_model_and_reasoning(self):
        route = {
            "provider_id": "xin route",
            "model": "gpt-5.6-sol",
            "reasoning_effort": "high",
        }
        with mock.patch.object(codex_panel, "_powershell_console", return_value="pwsh.exe"):
            self.assertEqual(
                codex_panel._codex_console_command("codex", route),
                [
                    "pwsh.exe",
                    "-NoExit",
                    "-Command",
                    "& 'codex' '-m' 'gpt-5.6-sol' '-c' 'model_provider=\"xin route\"' "
                    "'-c' 'model_reasoning_effort=\"high\"' '--yolo'",
                ],
            )

    def test_align_one_session_route_updates_model_and_reasoning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "state_5.sqlite"
            db = sqlite3.connect(database)
            with db:
                db.execute("""
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        model_provider TEXT NOT NULL,
                        rollout_path TEXT NOT NULL,
                        model TEXT,
                        reasoning_effort TEXT
                    )
                """)
                db.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                    ("thread-route", "mc", "", "gpt-5.6-sol", "medium"),
                )
            db.close()

            with mock.patch.object(codex_panel, "CODEX_DB_FILE", database):
                result = codex_panel.align_codex_session_provider(
                    "thread-route", "mc", "gpt-5.6-terra", "high"
                )

            db = sqlite3.connect(database)
            row = db.execute(
                "SELECT model_provider, model, reasoning_effort FROM threads WHERE id = ?",
                ("thread-route",),
            ).fetchone()
            db.close()
            self.assertEqual(row, ("mc", "gpt-5.6-terra", "high"))
            self.assertEqual(
                result,
                {
                    "found": True,
                    "db_updated": True,
                    "rollout_updated": False,
                    "effort_rollout_updated": False,
                    "model_updated": True,
                    "reasoning_updated": True,
                },
            )

    def test_write_config_clears_unspecified_model_and_reasoning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text(
                'model = "old"\n'
                'model_reasoning_effort = "high"\n'
                'model_provider = "old_provider"\n',
                encoding="utf-8",
            )
            route = codex_panel._normalise_route({
                "name": "Default model route",
                "provider_id": "example",
                "wire_api": "responses",
            })
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)

            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertNotIn("model", parsed)
            self.assertNotIn("model_reasoning_effort", parsed)
            self.assertEqual(parsed["model_provider"], "example")

    def test_write_config_persists_disable_response_storage(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            route = codex_panel._normalise_route({
                "name": "Storage disabled",
                "provider_id": "example",
                "disable_response_storage": True,
            })
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)
            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertIs(parsed["disable_response_storage"], True)

            route["disable_response_storage"] = False
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)
            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertIs(parsed["disable_response_storage"], False)

    def test_route_web_search_defaults_on_and_accepts_labels(self):
        self.assertTrue(codex_panel._normalise_route({"name": "Default"})["web_search"])
        self.assertTrue(
            codex_panel._normalise_route({"name": "Label on", "web_search": "开启（默认）"})["web_search"]
        )
        self.assertFalse(
            codex_panel._normalise_route({"name": "Label off", "web_search": "关闭"})["web_search"]
        )

    def test_write_config_disables_web_search_and_restores_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text('web_search = "cached"\n', encoding="utf-8")
            route = codex_panel._normalise_route({
                "name": "Mimo",
                "provider_id": "example",
                "web_search": False,
            })
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)
            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(parsed["web_search"], "disabled")

            route["web_search"] = True
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)
            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertNotIn("web_search", parsed)

    def test_write_config_preserves_existing_enabled_web_search_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text('web_search = "live"\n', encoding="utf-8")
            route = codex_panel._normalise_route({
                "name": "Search enabled",
                "provider_id": "example",
                "web_search": True,
            })
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)
            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(parsed["web_search"], "live")

    def test_codex_cli_args_disable_web_search_only_when_route_says_off(self):
        route = codex_panel._normalise_route({
            "name": "Mimo",
            "provider_id": "example",
            "web_search": False,
        })
        self.assertIn('web_search="disabled"', codex_panel._codex_cli_config_args(route))
        route["web_search"] = True
        self.assertNotIn('web_search="disabled"', codex_panel._codex_cli_config_args(route))

    def test_fast_visibility_sync_does_not_scan_rollout_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "state_5.sqlite"
            db = sqlite3.connect(database)
            with db:
                db.execute("""
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        model_provider TEXT NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0,
                        preview TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'cli'
                    )
                """)
                db.execute(
                    "INSERT INTO threads (id, model_provider, preview) VALUES (?, ?, ?)",
                    ("thread-fast", "old", "visible session"),
                )
            db.close()
            with mock.patch.object(codex_panel, "CODEX_DB_FILE", database), mock.patch.object(
                codex_panel, "CODEX_DB_BACKUP_DIR", root / "db-backups"
            ), mock.patch.object(
                codex_panel, "_iter_rollouts", side_effect=AssertionError("rollouts scanned")
            ):
                result = codex_panel.sync_codex_session_visibility("fast")
            self.assertEqual(result.rollout_total, 0)
            self.assertEqual(result.db_matching, 1)
            self.assertEqual(result.picker_visible, 1)

    def test_applying_route_never_syncs_session_visibility(self):
        panel = object.__new__(codex_panel.CodexPanel)
        panel.refresh_status = mock.Mock()
        panel.status_var = mock.Mock()
        route = codex_panel._normalise_route({
            "name": "Fast route",
            "provider_id": "fast",
            "wire_api": "responses",
        })
        panel.routes = [route]
        panel.selected_index = mock.Mock(return_value=0)
        panel.refresh_list = mock.Mock()
        with mock.patch.object(codex_panel, "_write_codex_config", return_value=None), mock.patch.object(
            codex_panel, "sync_codex_session_visibility"
        ) as sync_visibility:
            panel._apply(route)
        sync_visibility.assert_not_called()
        panel.refresh_status.assert_called_once_with()
        panel.refresh_list.assert_called_once_with(0)
        panel.status_var.set.assert_called_once_with("已应用：Fast route")

    def test_resume_database_optimizer_removes_old_sync_and_compacts_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "state_5.sqlite"
            db = sqlite3.connect(database)
            with db:
                db.execute("""
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        first_user_message TEXT NOT NULL,
                        preview TEXT NOT NULL,
                        model_provider TEXT NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE codex_resume_visibility_settings (
                        id INTEGER PRIMARY KEY,
                        model_provider TEXT NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TRIGGER codex_resume_visibility_after_insert
                    AFTER INSERT ON threads BEGIN SELECT 1; END
                """)
                db.execute("""
                    CREATE TRIGGER codex_resume_visibility_after_update
                    AFTER UPDATE ON threads BEGIN SELECT 1; END
                """)
                db.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                    ("thread-1", "t" * 5000, "m" * 5000, "p" * 5000, "test"),
                )
            db.close()

            with mock.patch.object(codex_panel, "CODEX_DB_FILE", database):
                result = codex_panel.optimize_codex_resume_database()

            db = sqlite3.connect(database)
            lengths = db.execute("""
                SELECT length(title), length(first_user_message), length(preview)
                FROM threads
            """).fetchone()
            old_objects = db.execute("""
                SELECT name FROM sqlite_master
                WHERE name LIKE 'codex_resume_visibility_%'
            """).fetchall()
            integrity = db.execute("PRAGMA quick_check").fetchone()[0]
            db.close()
            self.assertEqual(lengths, (512, 2048, 2048))
            self.assertEqual(old_objects, [])
            self.assertEqual(integrity, "ok")
            self.assertEqual(result.truncated_rows, 1)
            self.assertTrue(result.removed_visibility_sync)
            self.assertTrue(result.vacuumed)

    def test_align_one_session_provider_updates_db_and_rollout_meta(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sessions = root / "sessions" / "2026" / "01" / "01"
            sessions.mkdir(parents=True)
            rollout = sessions / "rollout-2026-01-01T00-00-00-019f-test.jsonl"
            first = json.dumps({
                "type": "session_meta",
                "payload": {
                    "id": "019f-test-session",
                    "cwd": r"D:\\project",
                    "source": "cli",
                    "model_provider": "cpa",
                },
            }, separators=(",", ":")).encode() + b"\n"
            parent = json.dumps({
                "type": "session_meta",
                "payload": {
                    "id": "019f-parent-session",
                    "cwd": r"D:\\project",
                    "source": "cli",
                    "model_provider": "mc",
                },
            }, separators=(",", ":")).encode() + b"\n"
            event = b'{"type":"event_msg","payload":{"model_provider":"mc"}}\n'
            rollout.write_bytes(first + parent + event)
            database = root / "state_5.sqlite"
            db = sqlite3.connect(database)
            with db:
                db.execute("""
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        model_provider TEXT NOT NULL,
                        rollout_path TEXT NOT NULL
                    )
                """)
                db.execute(
                    "INSERT INTO threads VALUES (?, ?, ?)",
                    ("019f-test-session", "mc", str(rollout)),
                )
            db.close()

            with mock.patch.object(codex_panel, "CODEX_DB_FILE", database):
                result = codex_panel.align_codex_session_provider(
                    "019f-test-session", "xin gpt5.6sol"
                )

            db = sqlite3.connect(database)
            provider = db.execute(
                "SELECT model_provider FROM threads WHERE id = ?",
                ("019f-test-session",),
            ).fetchone()[0]
            db.close()
            updated_lines = [
                json.loads(line) for line in rollout.read_bytes().splitlines()
            ]
            self.assertEqual(provider, "xin gpt5.6sol")
            self.assertEqual(
                [line["payload"]["model_provider"] for line in updated_lines],
                ["xin gpt5.6sol", "xin gpt5.6sol", "mc"],
            )
            self.assertEqual(
                result,
                {"found": True, "db_updated": True, "rollout_updated": True},
            )

    def test_align_session_rewrites_effort_in_rollout_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "state_5.sqlite"
            rollout = root / "rollout-test.jsonl"
            lines = [
                {"type": "session_meta", "payload": {"model_provider": "old"}},
                {"type": "turn_context", "payload": {"effort": "low",
                 "reasoning_effort": "low"}},
                {"type": "event_msg", "payload": {"type": "thread_settings_applied",
                 "thread_settings": {"reasoning_effort": "low", "model": "m"}}},
                {"type": "other", "payload": {"text": "low"}},
            ]
            rollout.write_text(
                "".join(json.dumps(item) + "\n" for item in lines), encoding="utf-8"
            )
            db = sqlite3.connect(database)
            with db:
                db.execute(
                    "CREATE TABLE threads (id TEXT PRIMARY KEY, model_provider TEXT NOT NULL, "
                    "rollout_path TEXT NOT NULL, model TEXT, reasoning_effort TEXT)"
                )
                db.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                    ("thread-effort", "old", str(rollout), "gpt-test", "low"),
                )
            db.close()

            with mock.patch.object(codex_panel, "CODEX_DB_FILE", database):
                result = codex_panel.align_codex_session_provider(
                    "thread-effort", "new", "gpt-test", "high"
                )

            values = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(values[0]["payload"]["model_provider"], "new")
            self.assertEqual(values[1]["payload"]["effort"], "high")
            self.assertEqual(values[1]["payload"]["reasoning_effort"], "high")
            self.assertEqual(values[2]["payload"]["thread_settings"]["reasoning_effort"], "high")
            self.assertEqual(values[3]["payload"]["text"], "low")
            self.assertTrue(result["effort_rollout_updated"])

    def test_move_session_changes_route_without_launching_binary(self):
        panel = object.__new__(codex_panel.CodexPanel)
        panel.session_id_var = mock.Mock()
        panel.session_id_var.get.return_value = "019f-test-session"
        panel.status_var = mock.Mock()
        panel._selected_route = mock.Mock(
            return_value={"name": "Xin", "provider_id": "xin"}
        )
        panel._apply = mock.Mock()
        panel._launch_binary = mock.Mock()
        with mock.patch.object(
            codex_panel,
            "align_codex_session_provider",
            return_value={"found": True, "db_updated": True, "rollout_updated": True},
        ) as align:
            panel.move_session_to_selected_route()

        align.assert_called_once_with("019f-test-session", "xin")
        panel._apply.assert_called_once_with({"name": "Xin", "provider_id": "xin"})
        panel._launch_binary.assert_not_called()

    def test_move_session_uses_route_effort_without_prompt(self):
        panel = object.__new__(codex_panel.CodexPanel)
        panel.session_id_var = mock.Mock()
        panel.session_id_var.get.return_value = "019f-test-session"
        panel.status_var = mock.Mock()
        panel._apply = mock.Mock()
        panel._selected_route = mock.Mock(
            return_value={
                "name": "DeepSeek",
                "provider_id": "mc",
                "model": "deepseek-v4.1-flash",
                "reasoning_effort": "high",
            }
        )
        with mock.patch.object(
            codex_panel.simpledialog, "askstring"
        ) as prompt, mock.patch.object(
            codex_panel,
            "align_codex_session_provider",
            return_value={
                "found": True,
                "db_updated": True,
                "rollout_updated": False,
                "effort_rollout_updated": True,
            },
        ) as align:
            panel.move_session_to_selected_route()

        prompt.assert_not_called()
        align.assert_called_once_with(
            "019f-test-session", "mc", "deepseek-v4.1-flash", "high"
        )

    def test_openai_endpoint_builder(self):
        self.assertEqual(
            codex_panel._openai_url("https://api.example/v1", "responses"),
            "https://api.example/v1/responses",
        )
        self.assertEqual(
            codex_panel._openai_url("https://api.example", "chat/completions"),
            "https://api.example/v1/chat/completions",
        )
        self.assertEqual(
            codex_panel._openai_url("https://api.example/v1/responses", "responses"),
            "https://api.example/v1/responses",
        )

    def test_write_config_keeps_address_and_omits_non_responses_wire_api(self):
        route = codex_panel._normalise_route({
            "name": "Legacy Chat",
            "provider_id": "legacy",
            "base_url": "https://relay.example/v1/chat/completions",
            "wire_api": "（不追加）",
        })
        self.assertEqual(route["base_url"], "https://relay.example/v1/chat/completions")
        self.assertEqual(route["wire_api"], "")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "config.toml"
            config.write_text(
                '[model_providers.legacy]\nwire_api = "responses"\n',
                encoding="utf-8",
            )
            with mock.patch.object(codex_panel, "CODEX_HOME", root), mock.patch.object(
                codex_panel, "CODEX_CONFIG_FILE", config
            ):
                codex_panel._write_codex_config(route)
            parsed = codex_panel.tomllib.loads(config.read_text(encoding="utf-8"))
        provider = parsed["model_providers"]["legacy"]
        self.assertEqual(provider["base_url"], "https://relay.example/v1/chat/completions")
        self.assertNotIn("wire_api", provider)


if __name__ == "__main__":
    unittest.main()

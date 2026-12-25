import json
import unittest
from unittest import mock

import benchmark


class BenchmarkTests(unittest.TestCase):
    def test_speed_delta_parses_codex_and_claude_events(self):
        self.assertEqual(
            benchmark._speed_delta("codex", {"type": "response.output_text.delta", "delta": "hello"}),
            "hello",
        )
        self.assertEqual(
            benchmark._speed_delta("claude", {"type": "content_block_delta", "delta": {"text": "world"}}),
            "world",
        )
        self.assertEqual(benchmark._speed_delta("codex", {"type": "response.completed"}), "")

    def test_output_tokens_reads_usage(self):
        objects = [
            {"type": "response.completed", "response": {"usage": {"output_tokens": 123}}},
            {"type": "message_delta", "usage": {"output_tokens": 45}},
        ]
        self.assertEqual(benchmark._output_tokens(objects), 168)

    def test_speed_payload_uses_responses_and_messages(self):
        codex_url, codex_payload, codex_headers, model = benchmark._speed_payload(
            {"base_url": "https://api.example/v1", "model": "gpt-x", "api_key": "k"},
            "codex",
            "hi",
        )
        self.assertEqual(codex_url, "https://api.example/v1/responses")
        self.assertEqual(codex_payload["model"], "gpt-x")
        self.assertTrue(codex_payload["stream"])
        self.assertEqual(codex_headers["Authorization"], "Bearer k")
        self.assertEqual(model, "gpt-x")

        claude_url, claude_payload, claude_headers, _ = benchmark._speed_payload(
            {"base_url": "https://api.example/v1", "model": "claude-x", "api_key": "k"},
            "claude",
            "hi",
        )
        self.assertEqual(claude_url, "https://api.example/v1/messages")
        self.assertTrue(claude_payload["stream"])
        self.assertEqual(claude_headers["Authorization"], "Bearer k")

    def test_missing_model_is_reported_without_request(self):
        result = benchmark.run_route_speed_test({"model": ""}, "codex")
        self.assertFalse(result["ok"])
        self.assertIn("模型", result["error"])

    def test_incomplete_read_is_retryable(self):
        import http.client

        self.assertTrue(
            benchmark._is_retryable_network_error(
                http.client.IncompleteRead(b"", 100)
            )
        )

    def test_stream_interruption_retries_same_route(self):
        import http.client

        calls = []

        class Response:
            status = 200

            def __init__(self):
                self.lines = [
                    b'data: {"type":"response.output_text.delta","delta":"Hi"}\n',
                    b'data: {"type":"response.completed","response":{"usage":{"output_tokens":5}}}\n',
                    b"data: [DONE]\n",
                ]

            def readline(self):
                return self.lines.pop(0) if self.lines else b""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def flaky_open(request, timeout=None):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise http.client.IncompleteRead(b"", 100)
            return Response()

        with mock.patch.object(benchmark, "open_app_request", flaky_open), \
                mock.patch.object(
                    benchmark,
                    "load_network_config",
                    return_value={"mode": "http", "host": "127.0.0.1", "port": 7891},
                ):
            result = benchmark.run_route_speed_test(
                {"base_url": "https://api.example/v1", "model": "gpt-x", "api_key": "k"},
                "codex",
            )

        self.assertTrue(result["ok"], result)
        self.assertEqual(len(calls), 2)

    def test_retryable_network_errors(self):
        self.assertTrue(benchmark._is_retryable_network_error(OSError(10061, "refused")))
        self.assertTrue(
            benchmark._is_retryable_network_error(
                ConnectionError("Remote end closed connection without response")
            )
        )
        self.assertTrue(benchmark._is_retryable_network_error(TimeoutError("timed out")))
        self.assertFalse(benchmark._is_retryable_network_error(ValueError("bad")))

    def test_direct_failure_falls_back_to_local_proxy(self):
        expected_proxy = "http://127.0.0.1:7891"
        opened = []

        class Response:
            status = 200

            def __init__(self):
                self.lines = [
                    b'data: {"type":"response.output_text.delta","delta":"Hi"}\n',
                    b'data: {"type":"response.completed","response":{"usage":{"output_tokens":5}}}\n',
                    b"data: [DONE]\n",
                ]

            def readline(self):
                return self.lines.pop(0) if self.lines else b""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def failing_direct(request, timeout=None):
            raise OSError(10061, "actively refused it")

        class FakeOpener:
            def open(self, request, timeout=None):
                opened.append(request.full_url)
                return Response()

        def fake_build_opener(config=None):
            return FakeOpener()

        with mock.patch.object(benchmark, "open_app_request", failing_direct), \
                mock.patch.object(
                    benchmark,
                    "load_network_config",
                    return_value={"mode": "direct", "host": "127.0.0.1", "port": 7891},
                ), \
                mock.patch.object(benchmark, "build_app_opener", fake_build_opener), \
                mock.patch.object(benchmark, "network_config_display", return_value="直连"):
            result = benchmark.run_route_speed_test(
                {"base_url": "https://api.example/v1", "model": "gpt-x", "api_key": "k"},
                "codex",
            )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["via_proxy"], expected_proxy)
        self.assertEqual(opened, ["https://api.example/v1/responses"])

    def test_http_403_is_not_retried_through_proxy(self):
        import urllib.error

        calls = []

        def fake_open(request, timeout=None):
            calls.append(request.full_url)
            raise urllib.error.HTTPError(
                request.full_url,
                403,
                "Forbidden",
                {},
                mock.Mock(read=lambda *_: b'{"code":"SUBSCRIPTION_ACCESS_REQUIRED"}'),
            )

        with mock.patch.object(benchmark, "open_app_request", fake_open), \
                mock.patch.object(
                    benchmark,
                    "load_network_config",
                    return_value={"mode": "direct", "host": "127.0.0.1", "port": 7891},
                ), \
                mock.patch.object(benchmark, "network_config_display", return_value="直连"):
            result = benchmark.run_route_speed_test(
                {"base_url": "https://api.example/v1", "model": "gpt-x", "api_key": "k"},
                "codex",
            )

        self.assertFalse(result["ok"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["status"], 403)
        self.assertIn("SUBSCRIPTION_ACCESS_REQUIRED", result["error"])
        self.assertIn("直连", result["error"])


if __name__ == "__main__":
    unittest.main()

class SpeedStreamTests(unittest.TestCase):
    def test_streaming_speed_result(self):
        import io
        import time

        captured = {}

        class Response:
            status = 200

            def __init__(self):
                self.lines = [
                    b'data: {"type":"response.output_text.delta","delta":"Hello "}\n',
                    b'data: {"type":"response.output_text.delta","delta":"world"}\n',
                    b'data: {"type":"response.completed","response":{"usage":{"output_tokens":10}}}\n',
                    b'data: [DONE]\n',
                ]

            def readline(self):
                if not self.lines:
                    return b""
                time.sleep(0.01)
                return self.lines.pop(0)

        class Context:
            def __enter__(self):
                return Response()

            def __exit__(self, *args):
                return False

        def fake_open(request, timeout=None):
            captured["url"] = request.full_url
            captured["payload"] = json.loads(request.data)
            return Context()

        with mock.patch.object(benchmark, "open_app_request", fake_open):
            result = benchmark.run_route_speed_test(
                {"base_url": "https://api.example/v1", "model": "gpt-x", "api_key": "k"},
                "codex",
            )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output_tokens"], 10)
        self.assertEqual(result["text_length"], 11)
        self.assertIsNotNone(result["first_token_ms"])
        self.assertIsNotNone(result["token_per_second"])
        self.assertGreater(result["token_per_second"], 0)
        self.assertEqual(captured["url"], "https://api.example/v1/responses")

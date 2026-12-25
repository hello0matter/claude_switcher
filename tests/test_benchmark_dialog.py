import unittest
from unittest import mock

import benchmark_dialog


class _DummyTree:
    def __init__(self):
        self.items = {}

    def delete(self, *items):
        self.items.clear()

    def get_children(self):
        return tuple(self.items)

    def insert(self, _parent, _index, iid, values):
        self.items[iid] = values


class _DummyVar:
    def __init__(self):
        self.value = ""

    def set(self, value):
        self.value = value


class BenchmarkDialogTests(unittest.TestCase):
    def _make_dialog(self):
        dialog = benchmark_dialog.BenchmarkDialog.__new__(benchmark_dialog.BenchmarkDialog)
        dialog.tree = _DummyTree()
        dialog.results = {}
        dialog.status_var = _DummyVar()
        dialog.entries = []
        dialog.closed = False
        dialog.running = False
        return dialog

    def test_status_summary_explains_errors_concisely(self):
        dialog = self._make_dialog()
        self.assertEqual(
            dialog._status_summary(
                {"ok": False, "error": 'HTTP 403: {"code":"SUBSCRIPTION_ACCESS_REQUIRED"}'}
            ),
            "HTTP 403 需要订阅权限",
        )
        self.assertEqual(
            dialog._status_summary(
                {"ok": False, "error": "WinError 10061: connection refused"}
            ),
            "连接被拒绝（已试代理）",
        )
        self.assertEqual(
            dialog._status_summary({"ok": True, "via_proxy": "http://127.0.0.1:7891"}),
            "成功（经 http://127.0.0.1:7891）",
        )
        self.assertEqual(
            dialog._status_summary(
                {"ok": False, "error": "IncompleteRead(0 bytes read)"}
            ),
            "流式连接中断",
        )

    def test_refresh_shows_readable_status_instead_of_raw_error(self):
        dialog = self._make_dialog()
        dialog.entries = [
            {
                "name": "route-a",
                "kind": "codex",
                "route": {"model": "gpt-x"},
            }
        ]
        dialog.results = {
            "route-a": {
                "ok": False,
                "model": "gpt-x",
                "latency_ms": 1200,
                "error": 'HTTP 403: {"code":"SUBSCRIPTION_ACCESS_REQUIRED"}',
            }
        }
        dialog._refresh()
        values = dialog.tree.items["route-a"]
        self.assertEqual(values[-1], "HTTP 403 需要订阅权限")
        self.assertNotIn("SUBSCRIPTION_ACCESS_REQUIRED", values[-1])


if __name__ == "__main__":
    unittest.main()

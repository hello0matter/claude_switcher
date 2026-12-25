import copy
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from benchmark import SPEED_PROMPT, run_route_speed_test


class BenchmarkDialog(tk.Toplevel):
    """Run the same speed prompt against one or more routes."""

    def __init__(self, parent, entries):
        super().__init__(parent)
        self.title("路线速度测试")
        self.geometry("900x560")
        self.minsize(760, 430)
        counts = {}
        self.entries = []
        for original in entries:
            entry = dict(original)
            base_name = entry.get("name", "未命名")
            counts[base_name] = counts.get(base_name, 0) + 1
            entry["name"] = (
                base_name if counts[base_name] == 1 else f"{base_name} #{counts[base_name]}"
            )
            self.entries.append(entry)
        self.results = {}
        self.running = False
        self.closed = False
        self.status_var = tk.StringVar(value="未开始；不会修改路线或 Session")
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _build_ui(self):
        intro = (
            "所有路线使用同一个固定长提示词，测量首字延迟、总耗时、输出 token 数和输出速度。"
            "同一条路线可以多选对比。"
        )
        tk.Label(self, text=intro, anchor="w", justify="left", fg="#555").pack(fill="x", padx=12, pady=(10, 4))
        controls = tk.Frame(self)
        controls.pack(fill="x", padx=12, pady=(0, 8))
        tk.Button(
            controls, text="开始路线速度测试", command=self._start,
            bg="#1565C0", fg="white", relief="flat", pady=5,
        ).pack(side="left")
        tk.Button(controls, text="停止", command=self._stop).pack(side="left", padx=(6, 0))
        tk.Label(controls, textvariable=self.status_var, fg="#666").pack(side="right")

        body = tk.Frame(self)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        columns = ("route", "model", "first", "tokens", "seconds", "speed", "status")
        self.tree = ttk.Treeview(body, columns=columns, show="headings")
        headings = {
            "route": "路线",
            "model": "模型",
            "first": "首字延迟 ms",
            "tokens": "输出 tokens",
            "seconds": "总耗时 s",
            "speed": "速度 tokens/s",
            "status": "状态",
        }
        widths = {"route": 190, "model": 170, "first": 100, "tokens": 90, "seconds": 90, "speed": 110, "status": 150}
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(column, width=widths[column], anchor="w")
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.tree.bind("<Double-Button-1>", self._show_detail)
        tk.Label(
            self,
            text="速度按输出 token ÷ 首字到结束的生成时间计算；如果网关没有返回 usage，只显示总耗时。",
            anchor="w", justify="left", fg="#8a5a00",
        ).pack(fill="x", padx=12, pady=(0, 10))
        self._refresh()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        for entry in self.entries:
            result = self.results.get(entry["name"])
            if not result:
                values = (entry["name"], entry["route"].get("model", ""), "", "", "", "", "等待")
            else:
                values = (
                    entry["name"],
                    result.get("model", ""),
                    result.get("first_token_ms") if result.get("first_token_ms") is not None else "-",
                    result.get("output_tokens") if result.get("output_tokens") is not None else "未返回",
                    f"{result['latency_ms'] / 1000:.1f}" if result.get("latency_ms") is not None else "-",
                    result.get("token_per_second") if result.get("token_per_second") is not None else "-",
                    self._status_summary(result),
                )
            self.tree.insert("", "end", iid=entry["name"], values=values)

    def _start(self):
        if self.running:
            return
        self.running = True
        self.results.clear()
        self._refresh()
        threading.Thread(target=self._run, daemon=True).start()

    def _stop(self):
        self.running = False
        self.status_var.set("正在停止：当前请求完成后停止其余路线。")

    def _run(self):
        for offset, entry in enumerate(self.entries, 1):
            if self.closed or not self.running:
                break
            self.after(0, self.status_var.set, f"测试中 {offset}/{len(self.entries)}：{entry['name']}")
            result = run_route_speed_test(copy.deepcopy(entry["route"]), entry["kind"], prompt=SPEED_PROMPT)
            self.results[entry["name"]] = result
            self.after(0, self._refresh)
        self.running = False
        if not self.closed:
            self.after(0, self.status_var.set, "测试完成；双击路线可查看详情")

    def _status_summary(self, result):
        if result.get("ok"):
            proxy = result.get("via_proxy")
            return f"成功（经 {proxy}）" if proxy else "成功"
        error = str(result.get("error") or "")
        if "403" in error and "SUBSCRIPTION_ACCESS_REQUIRED" in error:
            return "HTTP 403 需要订阅权限"
        if "403" in error:
            return "HTTP 403 无权限"
        if "401" in error:
            return "HTTP 401 密钥无效"
        if "404" in error:
            return "HTTP 404 模型/接口不存在"
        if "incompleteread" in error.lower() or "remote end closed" in error.lower() or "unexpected eof" in error.lower():
            if "已尝试本机 127.0.0.1:7891 代理" in error:
                return "流式连接中断（已试本机代理）"
            return "流式连接中断"
        if "10061" in error or "连接被拒绝" in error:
            return "连接被拒绝（已试代理）"
        if "11001" in error or "11002" in error or "getaddrinfo" in error:
            return "DNS 解析失败"
        if "timed out" in error.lower() or "timeout" in error.lower():
            return "连接超时"
        if "没有可用的网络" in error:
            return "没有可用网络"
        if "没有设置模型" in error:
            return "没有模型"
        return "失败（双击看详情）"

    def _show_detail(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        name = selection[0]
        result = self.results.get(name)
        if not result:
            return
        lines = [
            f"路线：{name}",
            f"模型：{result.get('model') or '-'}",
            f"首字延迟：{result.get('first_token_ms') if result.get('first_token_ms') is not None else '-'} ms",
            f"总耗时：{result.get('latency_ms', 0) / 1000:.1f} s",
            f"输出 tokens：{result.get('output_tokens') if result.get('output_tokens') is not None else '未返回'}",
            f"速度：{result.get('token_per_second') if result.get('token_per_second') is not None else '-'} tokens/s",
            "",
            f"状态：{self._status_summary(result)}",
        ]
        if result.get("via_proxy"):
            lines.append(f"网络：经 {result['via_proxy']}")
        if result.get("error"):
            lines.append(f"错误：{result['error']}")
        messagebox.showinfo("速度测试详情", "\n".join(lines), parent=self)

    def _close(self):
        self.closed = True
        self.running = False
        self.destroy()

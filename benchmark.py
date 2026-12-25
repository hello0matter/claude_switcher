"""Route speed tests: measure first-token latency, total time and tokens/s.

The suite sends one fixed long prompt to every selected route and reads the
streamed response. It does not score answer correctness.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from app_network import (
    build_app_opener,
    describe_network_error,
    load_network_config,
    network_config_display,
    open_app_request,
)


def _endpoint(base_url, suffix):
    base = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    if base.endswith("/" + suffix):
        return base
    if base.endswith("/v1"):
        return base + "/" + suffix
    return base + "/v1/" + suffix


def _objects(body):
    objects = []
    for raw in str(body or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("event:") or line == "data: [DONE]":
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
        try:
            item = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(item, dict):
            objects.append(item)
    if not objects:
        try:
            item = json.loads(body)
        except (TypeError, ValueError):
            item = None
        if isinstance(item, dict):
            objects.append(item)
    return objects


SPEED_PROMPT = (
    "Please write a detailed, step-by-step explanation of how a bicycle works, "
    "covering frame, wheels, pedals, chain, gears and brakes. "
    "Write at least 250 words and do not use any tools."
)


def _output_tokens(objects):
    """Return output token count from Codex/Claude usage events, or None."""
    output_tokens = 0
    found = False
    for item in objects:
        candidates = [item]
        if isinstance(item.get("response"), dict):
            candidates.append(item["response"])
        if isinstance(item.get("message"), dict):
            candidates.append(item["message"])
        for candidate in candidates:
            usage = candidate.get("usage")
            if not isinstance(usage, dict):
                continue
            value = usage.get("output_tokens", usage.get("output_token_count"))
            if isinstance(value, int):
                output_tokens += value
                found = True
    return output_tokens if found else None


def _speed_payload(route, kind, prompt, max_tokens=1400):
    model = str(route.get("model") or "").strip()
    if kind == "codex":
        url = _endpoint(route.get("base_url"), "responses")
        payload = {
            "model": model,
            "instructions": "Do not call tools. Write flowing prose, no markdown tables.",
            "input": prompt,
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": "codex-cli/route-switcher",
        }
        api_key = route.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
    else:
        url = _endpoint(route.get("base_url") or "https://api.anthropic.com", "messages")
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": "Do not call tools. Write flowing prose, no markdown tables.",
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Anthropic-Version": "2023-06-01",
            "User-Agent": "claude-code/route-switcher",
        }
        auth_var = str(route.get("auth_var") or "ANTHROPIC_AUTH_TOKEN").upper()
        api_key = route.get("api_key") or os.environ.get(auth_var, "")
        if not api_key:
            alternate = "ANTHROPIC_API_KEY" if auth_var != "ANTHROPIC_API_KEY" else "ANTHROPIC_AUTH_TOKEN"
            api_key = os.environ.get(alternate, "")
        if api_key:
            if auth_var == "ANTHROPIC_API_KEY":
                headers["x-api-key"] = api_key
            else:
                headers["Authorization"] = "Bearer " + api_key
    return url, payload, headers, model


def _speed_delta(kind, item):
    """Return text delta carried by one SSE JSON object, or ''."""
    event_type = item.get("type")
    if kind == "codex":
        if event_type == "response.output_text.delta":
            delta = item.get("delta")
            return delta if isinstance(delta, str) else ""
        if event_type == "response.output_text.done":
            text = item.get("text")
            return text if isinstance(text, str) else ""
    else:
        if event_type == "content_block_delta":
            delta = item.get("delta")
            if isinstance(delta, dict) and isinstance(delta.get("text"), str):
                return delta["text"]
        if event_type == "content_block_start":
            content = item.get("content_block")
            if isinstance(content, dict) and isinstance(content.get("text"), str):
                return content["text"]
    return ""


def _is_retryable_network_error(exc):
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "10061", "connection refused", "10054", "10053", "10060",
            "connection reset", "connection aborted", "remote end closed",
            "incompleteread", "unexpected eof", "eof occurred",
            "11001", "11002", "getaddrinfo failed", "timed out", "timeout",
        )
    )


def _speed_attempt(open_func, request, kind, timeout):
    started = time.perf_counter()
    chunks = []
    first_token_at = None
    usage_objects = []
    try:
        with open_func(request, timeout=timeout) as response:
            status = response.status
            while True:
                raw = response.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line or line.startswith("event:") or line == "data: [DONE]":
                    continue
                if not line.startswith("data:"):
                    continue
                text = line[5:].strip()
                try:
                    item = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                usage_objects.append(item)
                delta = _speed_delta(kind, item)
                if delta:
                    if first_token_at is None:
                        first_token_at = time.perf_counter() - started
                    chunks.append(delta)
            finished = time.perf_counter() - started
    except urllib.error.HTTPError as exc:
        detail = exc.read(800).decode("utf-8", errors="replace")
        return {
            "ok": False, "status": exc.code, "retryable": False,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "first_token_ms": None, "token_per_second": None, "output_tokens": None,
            "text_length": 0, "error": f"HTTP {exc.code}: {detail[:400]}",
        }
    except Exception as exc:
        return {
            "ok": False, "status": 0, "retryable": _is_retryable_network_error(exc),
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "first_token_ms": None, "token_per_second": None, "output_tokens": None,
            "text_length": 0, "error": describe_network_error(exc),
        }

    text = "".join(chunks)
    tokens = _output_tokens(usage_objects)
    generation = max(finished - (first_token_at or 0), 0.001)
    tps = (tokens / generation) if tokens else None
    error = "" if status == 200 else f"HTTP {status}"
    return {
        "ok": status == 200 and bool(text),
        "status": status,
        "retryable": False,
        "latency_ms": round(finished * 1000),
        "first_token_ms": round(first_token_at * 1000) if first_token_at is not None else None,
        "token_per_second": round(tps, 1) if tps else None,
        "output_tokens": tokens,
        "text_length": len(text),
        "error": error,
    }


def run_route_speed_test(route, kind, timeout=120, prompt=None):
    """Measure first-token latency, total time, output tokens and tokens/s."""
    model = str(route.get("model") or "").strip()
    if not model:
        return {
            "ok": False, "model": "", "latency_ms": 0, "first_token_ms": None,
            "token_per_second": None, "output_tokens": None, "text_length": 0,
            "error": "路线没有设置模型",
        }
    prompt = prompt or SPEED_PROMPT
    url, payload, headers, model = _speed_payload(route, kind, prompt)
    body = json.dumps(payload).encode("utf-8")

    def make_request():
        return urllib.request.Request(url, data=body, headers=headers, method="POST")

    config = load_network_config()
    attempts = [("configured", None, lambda request, timeout: open_app_request(request, timeout=timeout))]
    fallback_enabled = config.get("mode") == "direct"
    if config.get("mode") == "direct":
        for mode in ("http", "socks5h"):
            proxy_config = {"mode": mode, "host": "127.0.0.1", "port": 7891}
            try:
                opener = build_app_opener(proxy_config)
            except Exception:
                continue
            attempts.append((mode, proxy_config, opener.open))
    # An established route can occasionally drop a stream mid-response.
    # Retry once through the configured transport before falling back.
    if not fallback_enabled:
        attempts.append(("configured-retry", None, lambda request, timeout: open_app_request(request, timeout=timeout)))

    last_result = None
    errors = []
    for label, proxy_config, open_func in attempts:
        result = _speed_attempt(open_func, make_request(), kind, timeout)
        result["model"] = model
        if result["ok"]:
            if proxy_config:
                result["via_proxy"] = f"{proxy_config['mode']}://{proxy_config['host']}:{proxy_config['port']}"
            return result
        errors.append(result.get("error") or "未知错误")
        last_result = result
        if not result.get("retryable"):
            break

    if last_result is None:
        last_result = {
            "ok": False, "model": model, "latency_ms": 0, "first_token_ms": None,
            "token_per_second": None, "output_tokens": None, "text_length": 0,
            "error": "没有可用的网络连接",
        }
    last_result["model"] = model
    last_error = last_result.get("error") or "连接失败"
    if errors:
        last_result["error"] = "；".join(dict.fromkeys(errors))
    if fallback_enabled:
        last_result["error"] = (
            f"{last_error}（本软件当前为{network_config_display()}；"
            "已尝试本机 127.0.0.1:7891 代理）。可在右上角“全局设置”切换网络模式。"
        )
    return last_result

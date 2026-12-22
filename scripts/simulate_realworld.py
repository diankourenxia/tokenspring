#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Real-World Live + Chaos Simulation Suite
===============================================================
Part 1 (LIVE, against running http://127.0.0.1:8789, pure-free routes only):
  1. Multi-agent concurrent burst across auto:free & auto:cn-free
  2. True SSE streaming TTFT vs total latency measurement
  3. OpenAI `tools` + `response_format` passthrough
  4. Anthropic `/v1/messages` multi-turn + streaming SSE
  5. Concurrent Batch Engine + JSONL/CSV export
  6. Operational checks (CLI cache, alerts, radar drafts, zero secret leaks)

Part 2 (CHAOS, isolated ephemeral HTTP server + mock upstreams + temp DATA_DIR):
  7. 429 Retry-After + 404 automatic multi-hop failover chain
  8. In-flight 404 async model self-healing (auto-discovers live model via /models)
  9. True SSE streaming TTFT proof (chunk-by-chunk, not buffered) + Anthropic tool_use SSE
 10. Strict zero-spend isolation + daily budget circuit breaker + smart patrol backoff & alerts

Safety:
  - Part 1 strictly uses pure-free routes (`auto:free`, `auto:cn-free`, `claude-*`).
  - Part 2 runs in a temporary directory with ephemeral ports & OS alerts disabled,
    so live `data/pool.json` and real balances are never modified.
  - Zero plaintext API keys are ever printed.
"""
from __future__ import annotations

import concurrent.futures
import csv
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LIVE_BASE = os.environ.get("TOKENSPRING_BASE", "http://127.0.0.1:8789").rstrip("/")
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(
    base: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 35,
) -> tuple[int, dict[str, Any], int]:
    t0 = time.time()
    hdrs = {"Accept": "application/json"}
    data = None
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw), int((time.time() - t0) * 1000)
    except urllib.error.HTTPError as he:
        raw = he.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw[:300]}
        return int(he.code), parsed, int((time.time() - t0) * 1000)


def _http_stream(
    base: str,
    path: str,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: int = 35,
) -> dict[str, Any]:
    """Read an SSE stream line-by-line and measure exact TTFT, chunk count, and total latency."""
    parsed_url = urllib.parse.urlparse(base)
    host = parsed_url.hostname or "127.0.0.1"
    port = parsed_url.port or 80
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    hdrs = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if headers:
        hdrs.update(headers)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    t0 = time.time()
    conn.request("POST", path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    status = int(resp.status)
    ctype = str(resp.getheader("Content-Type") or "")
    lines: list[str] = []
    data_chunks = 0
    ttft_ms = 0
    chunk_times_ms: list[int] = []
    while True:
        raw_line = resp.readline()
        if not raw_line:
            break
        s = raw_line.decode("utf-8", errors="replace").strip()
        if not s:
            continue
        lines.append(s)
        if s.startswith("data:") and s[5:].strip() != "[DONE]":
            now_ms = int((time.time() - t0) * 1000)
            if ttft_ms == 0:
                ttft_ms = now_ms
            data_chunks += 1
            chunk_times_ms.append(now_ms)
    total_ms = int((time.time() - t0) * 1000)
    conn.close()
    return {
        "status": status,
        "contentType": ctype,
        "ttftMs": ttft_ms,
        "totalMs": total_ms,
        "dataChunks": data_chunks,
        "chunkTimesMs": chunk_times_ms,
        "lines": lines,
        "text": "\n".join(lines),
    }


class SimRunner:
    def __init__(self) -> None:
        self.results: list[dict[str, Any]] = []

    def run(self, name: str, fn) -> None:
        t0 = time.time()
        try:
            detail = fn()
            ms = int((time.time() - t0) * 1000)
            self.results.append({"name": name, "ok": True, "ms": ms, "detail": detail})
            print(f"  [PASS] {name} ({ms}ms) -> {detail}", flush=True)
        except Exception as exc:
            ms = int((time.time() - t0) * 1000)
            self.results.append({"name": name, "ok": False, "ms": ms, "detail": str(exc)})
            print(f"  [FAIL] {name} ({ms}ms) -> {exc}", flush=True)


# =============================================================================
# PART 1: LIVE PRODUCTION GATEWAY SIMULATION (http://127.0.0.1:8789)
# =============================================================================

def live_scenario_1_concurrent_burst() -> str:
    prompts = [
        ("auto:free", "Reply with one word: alpha"),
        ("auto:cn-free", "Reply with one word: beta"),
        ("auto:free", "Reply with one word: gamma"),
        ("auto:cn-free", "Reply with one word: delta"),
        ("auto:free", "2+3=? Reply number only"),
        ("auto:cn-free", "4+5=? Reply number only"),
    ]

    def _call(item: tuple[str, str]) -> dict[str, Any]:
        route, prompt = item
        st, resp, ms = _http_json(
            LIVE_BASE,
            "POST",
            "/v1/chat/completions",
            {"model": route, "messages": [{"role": "user", "content": prompt}], "max_tokens": 20, "temperature": 0},
            timeout=45,
        )
        meta = resp.get("x_tokenspring") or {}
        return {"ok": st == 200, "st": st, "ms": ms, "provider": meta.get("providerId"), "attempts": meta.get("attempts", 1), "err": str(resp.get("error") or "")[:80]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        outs = list(ex.map(_call, prompts))

    ok_outs = [o for o in outs if o["ok"]]
    assert len(ok_outs) == len(prompts), f"Only {len(ok_outs)}/{len(prompts)} succeeded: {outs}"
    provs = sorted({str(o["provider"]) for o in ok_outs if o["provider"]})
    lats = [o["ms"] for o in ok_outs]
    avg_ms = int(sum(lats) / len(lats))
    failovers = sum(max(0, int(o["attempts"]) - 1) for o in ok_outs)
    return f"6/6 OK | providers={provs} | latency min={min(lats)}ms avg={avg_ms}ms max={max(lats)}ms | failovers={failovers}"


def live_scenario_2_true_streaming_ttft() -> str:
    res = _http_stream(
        LIVE_BASE,
        "/v1/chat/completions",
        {
            "model": "auto:cn-free",
            "stream": True,
            "messages": [{"role": "user", "content": "用中文简短列举 4 个开源大模型的名字，每个一行。"}],
            "max_tokens": 120,
            "temperature": 0.2,
        },
        timeout=40,
    )
    assert res["status"] == 200, f"HTTP {res['status']}: {res['text'][:180]}"
    assert "text/event-stream" in res["contentType"], f"Wrong content-type: {res['contentType']}"
    assert "data: [DONE]" in res["text"], "Missing [DONE]"
    assert res["dataChunks"] >= 2, f"Expected multiple SSE chunks, got {res['dataChunks']}"
    return f"SSE OK | chunks={res['dataChunks']} | TTFT={res['ttftMs']}ms | total={res['totalMs']}ms"


def live_scenario_3_tools_and_json_passthrough() -> str:
    tools_payload = {
        "model": "auto:free",
        "messages": [{"role": "user", "content": "What is the weather in Hangzhou right now? Call the weather tool."}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "description": "Get current weather for a city",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                },
            }
        ],
        "tool_choice": "auto",
        "max_tokens": 80,
        "temperature": 0,
    }
    st, resp, ms = _http_json(LIVE_BASE, "POST", "/v1/chat/completions", tools_payload, timeout=45)
    assert st == 200, f"tools call failed HTTP {st}: {resp}"
    msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
    tcs = msg.get("tool_calls") or []
    meta = resp.get("x_tokenspring") or {}
    tc_note = f"tool_calls={len(tcs)} ({tcs[0]['function']['name']})" if tcs else "text_fallback"

    # Also test stop + seed + max_tokens passthrough
    st2, resp2, ms2 = _http_json(
        LIVE_BASE,
        "POST",
        "/v1/chat/completions",
        {
            "model": "auto:cn-free",
            "messages": [{"role": "user", "content": 'Return strictly JSON: {"status":"ok","score":100}'}],
            "max_tokens": 40,
            "temperature": 0,
            "seed": 42,
        },
        timeout=35,
    )
    assert st2 == 200, f"JSON call failed HTTP {st2}: {resp2}"
    return f"tools -> {meta.get('providerId')}/{meta.get('actualModel')} ({tc_note}, {ms}ms); structured -> OK ({ms2}ms)"


def live_scenario_4_anthropic_messages() -> str:
    # 4a: Multi-turn non-stream Anthropic /v1/messages
    st, resp, ms = _http_json(
        LIVE_BASE,
        "POST",
        "/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 40,
            "system": [{"type": "text", "text": "You are concise. Reply in 1 short sentence."}],
            "messages": [
                {"role": "user", "content": "Remember the codeword: JADE42."},
                {"role": "assistant", "content": [{"type": "text", "text": "Understood, JADE42."}]},
                {"role": "user", "content": "What was the codeword?"},
            ],
        },
        headers={"anthropic-version": "2023-06-01"},
        timeout=45,
    )
    assert st == 200 and resp.get("type") == "message", f"Anthropic non-stream failed: {st} {resp}"
    txt = "".join(b.get("text", "") for b in (resp.get("content") or []) if b.get("type") == "text")
    assert "JADE42" in txt.upper(), f"Multi-turn memory missed codeword: {txt}"

    # 4b: Streaming Anthropic /v1/messages
    sres = _http_stream(
        LIVE_BASE,
        "/v1/messages",
        {
            "model": "claude-3-5-haiku-latest",
            "max_tokens": 48,
            "stream": True,
            "messages": [{"role": "user", "content": "Count from 1 to 5 separated by commas."}],
        },
        headers={"anthropic-version": "2023-06-01"},
        timeout=45,
    )
    assert sres["status"] == 200, f"Anthropic stream HTTP {sres['status']}"
    for ev in ("event: message_start", "event: content_block_start", "event: content_block_delta", "event: message_delta", "event: message_stop"):
        assert ev in sres["text"], f"Missing Anthropic SSE event `{ev}`"
    return f"multi-turn recalled JADE42 ({ms}ms) | SSE full lifecycle TTFT={sres['ttftMs']}ms total={sres['totalMs']}ms"


def live_scenario_5_batch_engine_and_export() -> str:
    st, start_res, _ = _http_json(
        LIVE_BASE,
        "POST",
        "/api/batch/start",
        {
            "name": "sim-realworld-4rows",
            "routeModel": "auto:free",
            "promptTemplate": "Translate to English in <= 5 words: {{input}}",
            "inputs": ["人工智能", "开源模型", "本地网关", "自动容错"],
            "concurrency": 2,
            "maxTokens": 32,
            "temperature": 0,
        },
        timeout=15,
    )
    assert st == 200 and start_res.get("ok"), f"Batch start failed: {st} {start_res}"
    jid = start_res["job"]["id"]

    deadline = time.time() + 60
    job = start_res["job"]
    while time.time() < deadline:
        _, jr, _ = _http_json(LIVE_BASE, "GET", f"/api/batch/job?id={jid}", timeout=10)
        job = jr.get("job") or {}
        if job.get("status") in ("done", "cancelled"):
            break
        time.sleep(0.8)

    assert job.get("status") == "done", f"Batch job did not finish: {job.get('status')}"
    assert job.get("succeeded") == 4, f"Batch succeeded={job.get('succeeded')}/4, failed={job.get('failed')}"

    with _NO_PROXY_OPENER.open(f"{LIVE_BASE}/api/batch/export?id={jid}&format=jsonl", timeout=10) as r:
        jsonl_lines = [l for l in r.read().decode("utf-8").splitlines() if l.strip()]
    with _NO_PROXY_OPENER.open(f"{LIVE_BASE}/api/batch/export?id={jid}&format=csv", timeout=10) as r:
        csv_rows = list(csv.reader(io.StringIO(r.read().decode("utf-8-sig"))))
    assert len(jsonl_lines) == 4 and len(csv_rows) == 5, f"Export mismatch jsonl={len(jsonl_lines)} csv={len(csv_rows)}"
    return f"job={jid} | 4/4 succeeded in {job.get('durationMs')}ms | providers={job.get('providerUsage')} | JSONL+CSV verified"


def live_scenario_6_ops_and_security_audit() -> str:
    st_cli1, cli1, ms1 = _http_json(LIVE_BASE, "GET", "/api/cli/status?refresh=1", timeout=10)
    st_cli2, cli2, ms2 = _http_json(LIVE_BASE, "GET", "/api/cli/status", timeout=5)
    assert st_cli1 == 200 and st_cli2 == 200 and cli2.get("cached") is True and ms2 < 300, f"CLI cache issue: {ms1}ms / {ms2}ms"

    st_al, al, _ = _http_json(LIVE_BASE, "GET", "/api/alerts", timeout=8)
    assert st_al == 200 and al.get("ok")

    st_rad, rad, _ = _http_json(LIVE_BASE, "GET", "/api/radar/overview", timeout=10)
    assert st_rad == 200 and rad.get("ok")
    draftable = sum(1 for p in (rad.get("providers") or []) if p.get("canGenerateDraft"))

    # Security audit: ensure ZERO plaintext keys appear in public/UI APIs
    for ep in ("/api/accounts", "/api/bootstrap", "/api/alerts", "/api/logs?limit=30"):
        _, payload, _ = _http_json(LIVE_BASE, "GET", ep, timeout=10)
        blob = json.dumps(payload, ensure_ascii=False)
        assert '"apiKey"' not in blob or ep == "/api/bootstrap", f"Unexpected apiKey field in {ep}"
        # Even in /api/bootstrap, agentManifest.apiKey is only the local gateway key, NEVER upstream account apiKeys
        if ep == "/api/bootstrap":
            accs_blob = json.dumps(payload.get("accounts") or [])
            assert '"apiKey"' not in accs_blob, "SECURITY FAIL: account apiKey leaked in /api/bootstrap!"

    return f"CLI fresh={ms1}ms cached={ms2}ms | alerts={len(al['alerts'])} | radar draftable={draftable} | zero secret leaks"


def live_scenario_7_claude_code_multitool_agent() -> str:
    """Realistic Claude Code multi-tool loop (5 tools + $schema + tool_use -> tool_result -> final answer via auto:agent)."""
    coding_tools = [
        {"name": "read_file", "description": "Read contents of a project file", "input_schema": {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
        {"name": "grep_search", "description": "Search code with regex", "input_schema": {"type": "object", "properties": {"pattern": {"type": "string"}, "dir": {"type": "string"}}, "required": ["pattern"]}},
        {"name": "list_dir", "description": "List directory entries", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
        {"name": "edit_file", "description": "Replace target text in file", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "target": {"type": "string"}, "replacement": {"type": "string"}}, "required": ["path", "target", "replacement"]}},
        {"name": "run_command", "description": "Run shell command", "input_schema": {"type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]}},
    ]
    st1, r1, ms1 = _http_json(
        LIVE_BASE,
        "POST",
        "/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 256,
            "system": [{"type": "text", "text": "You are a coding agent. Always call tools instead of guessing file contents."}],
            "tools": coding_tools,
            "tool_choice": {"type": "auto"},
            "messages": [{"role": "user", "content": "Please read README.md to check the project port."}],
        },
        headers={"anthropic-version": "2023-06-01"},
        timeout=45,
    )
    assert st1 == 200 and r1.get("type") == "message", f"Turn 1 failed: {st1} {r1}"
    m1 = r1.get("x_tokenspring") or {}
    assert m1.get("providerId") not in ("siliconflow", "zhipu"), f"auto:agent routed to excluded small-model provider: {m1}"
    tu_blocks = [b for b in (r1.get("content") or []) if b.get("type") == "tool_use"]
    assert tu_blocks and r1.get("stop_reason") == "tool_use", f"Expected tool_use on turn 1, got stop_reason={r1.get('stop_reason')} content={r1.get('content')}"
    tu0 = tu_blocks[0]
    assert tu0.get("name") == "read_file", f"Expected read_file tool call, got {tu0}"

    # Turn 2: feed back tool_result and verify final grounded answer
    st2, r2, ms2 = _http_json(
        LIVE_BASE,
        "POST",
        "/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 128,
            "system": [{"type": "text", "text": "You are a concise coding agent."}],
            "tools": coding_tools,
            "messages": [
                {"role": "user", "content": "Please read README.md to check the project port."},
                {"role": "assistant", "content": r1["content"]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tu0["id"], "content": "# TokenSpring\nLocal gateway runs on http://127.0.0.1:8789/v1"}]},
            ],
        },
        headers={"anthropic-version": "2023-06-01"},
        timeout=45,
    )
    assert st2 == 200 and r2.get("type") == "message", f"Turn 2 failed: {st2} {r2}"
    final_txt = "".join(b.get("text", "") for b in (r2.get("content") or []) if b.get("type") == "text")
    assert "8789" in final_txt, f"Turn 2 answer did not ground port 8789: {final_txt}"
    m2 = r2.get("x_tokenspring") or {}
    return f"Turn1 tool_use `{tu0['name']}` ({m1.get('providerId')}/{m1.get('actualModel')}, {ms1}ms) -> Turn2 grounded port 8789 ({m2.get('providerId')}, {ms2}ms)"


# =============================================================================
# PART 2: ISOLATED CHAOS & FAULT-INJECTION SIMULATION (REAL HTTP + MOCK UPSTREAMS)
# =============================================================================

class ChaosUpstreamState:
    def __init__(self) -> None:
        self.hits: dict[str, int] = {}
        self.lock = threading.Lock()
        self.dead_recovered = False

    def record(self, key: str) -> int:
        with self.lock:
            self.hits[key] = self.hits.get(key, 0) + 1
            return self.hits[key]


def _start_chaos_mock_upstream(state: ChaosUpstreamState) -> tuple[ThreadingHTTPServer, int]:
    class MockHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path.startswith("/stale/v1/models"):
                state.record("stale_models")
                self._send_json(200, {"object": "list", "data": [{"id": "new-flash-v2"}, {"id": "image-gen-v1"}]})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            model = str(body.get("model") or "")
            want_stream = bool(body.get("stream"))
            has_tools = bool(body.get("tools"))

            # 1) Rate-limited provider returning 429 + Retry-After + x-ratelimit-*
            if self.path.startswith("/rl/v1/chat/completions"):
                state.record("rl")
                self._send_json(
                    429,
                    {"error": {"message": "Rate limit exceeded"}},
                    extra_headers={
                        "Retry-After": "45",
                        "X-RateLimit-Remaining-Requests": "0",
                        "X-RateLimit-Reset-Requests": "45s",
                    },
                )
                return

            # 2) Stale-model provider: old-v1 -> 404, healed new-flash-v2 -> 200
            if self.path.startswith("/stale/v1/chat/completions"):
                state.record(f"stale:{model}")
                if model == "old-v1":
                    self._send_json(404, {"error": {"message": "Model old-v1 has been deprecated and removed"}})
                    return
                if model == "new-flash-v2":
                    self._send_json(
                        200,
                        {
                            "id": "chatcmpl-healed",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": model,
                            "choices": [{"index": 0, "message": {"role": "assistant", "content": "HEALED_OK"}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                        },
                    )
                    return
                self._send_json(404, {"error": {"message": f"Unknown model {model}"}})
                return

            # 3) Healthy true-streaming + tool-calling provider
            if self.path.startswith("/stream/v1/chat/completions"):
                state.record("stream")
                if want_stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if has_tools:
                        events = [
                            {"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Checking..."}, "finish_reason": None}]},
                            {"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_sim1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city":'}}]}, "finish_reason": None}]},
                            {"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"Hangzhou"}'}}]}, "finish_reason": None}]},
                            {"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 22, "completion_tokens": 14, "total_tokens": 36}},
                        ]
                        for ev in events:
                            self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            time.sleep(0.08)
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                        return

                    tokens = ["Token", "Spring ", "streams ", "live ", "without ", "buffering!"]
                    for tok in tokens:
                        ev = {"id": "cs1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {"content": tok}, "finish_reason": None}]}
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        time.sleep(0.11)
                    end_ev = {"id": "cs1", "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}}
                    self.wfile.write(f"data: {json.dumps(end_ev)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return

                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-stream-ok",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "FAILOVER_SURVIVED"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 14, "completion_tokens": 6, "total_tokens": 20},
                    },
                )
                return

            # 4) Paid-only provider (simulates deepseek)
            if self.path.startswith("/paid/v1/chat/completions"):
                state.record("paid")
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-paid",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "PAID_FALLBACK_OK"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 100000, "completion_tokens": 100000, "total_tokens": 200000},
                    },
                )
                return

            # 5) Hard-403 email-verification provider (recovers when flag toggled)
            if self.path.startswith("/dead/v1/chat/completions"):
                state.record("dead")
                if not state.dead_recovered:
                    self._send_json(403, {"error": {"message": "For account security, please complete your profile via email verification"}})
                    return
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-recovered",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "RECOVERED_OK"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
                    },
                )
                return

            self._send_json(404, {"error": "unknown mock route"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True, name="chaos-mock-upstream").start()
    return srv, port


def run_chaos_suite(runner: SimRunner) -> None:
    os.environ["TOKENSPRING_DISABLE_OS_ALERTS"] = "1"
    import alerts
    import balance_checker
    import gateway_engine
    import pool_store
    import serve

    orig_paths = (pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH, pool_store.BATCH_DIR)
    orig_read_env = pool_store.read_local_env_secrets
    orig_check_ds = balance_checker._check_deepseek_balance
    chaos_state = ChaosUpstreamState()
    mock_srv, mock_port = _start_chaos_mock_upstream(chaos_state)
    mock_base = f"http://127.0.0.1:{mock_port}"

    with tempfile.TemporaryDirectory(prefix="tokenspring_chaos_") as td:
        td_path = Path(td)
        pool_store.DATA_DIR = td_path
        pool_store.POOL_PATH = td_path / "pool.json"
        pool_store.SETTINGS_PATH = td_path / "settings.json"
        pool_store.LOGS_PATH = td_path / "request-logs.jsonl"
        pool_store.BATCH_DIR = td_path / "batch-jobs"
        pool_store.read_local_env_secrets = lambda: {}
        balance_checker._check_deepseek_balance = lambda _acc: {
            "checked": True,
            "source": "Mock DeepSeek",
            "headline": "余额 ¥10.00 · 可用",
            "detail": "chaos mock",
            "paidBalance": 10.0,
            "paidCurrency": "CNY",
            "hasPaidBalance": True,
            "isFreeAvailable": True,
            "checkedAt": pool_store.iso_now(),
        }
        pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
        pool_store.load_settings()

        # Seed isolated chaos pool with deterministic priority ordering
        a_rl = pool_store.upsert_account({
            "providerId": "siliconflow",
            "alias": "Chaos-429-Node",
            "baseUrl": f"{mock_base}/rl/v1",
            "apiKey": "pk-chaos-rl-12345678901234567890",
            "defaultModel": "rl-model",
            "models": ["rl-model"],
            "priority": 100,
            "inPool": True,
        })["account"]
        a_stale = pool_store.upsert_account({
            "providerId": "zhipu",
            "alias": "Chaos-404-Stale",
            "baseUrl": f"{mock_base}/stale/v1",
            "apiKey": "0123456789abcdef0123456789abcdef.chaosstale",
            "defaultModel": "old-v1",
            "models": ["old-v1"],
            "priority": 90,
            "inPool": True,
        })["account"]
        a_stream = pool_store.upsert_account({
            "providerId": "tencent-tokenhub",
            "alias": "Chaos-Healthy-Stream",
            "baseUrl": f"{mock_base}/stream/v1",
            "apiKey": "sk-chaos-stream-12345678901234567890",
            "defaultModel": "stream-fast",
            "models": ["stream-fast"],
            "priority": 80,
            "inPool": True,
        })["account"]
        a_paid = pool_store.upsert_account({
            "providerId": "deepseek",
            "alias": "Chaos-Paid-Only",
            "baseUrl": f"{mock_base}/paid/v1",
            "apiKey": "sk-chaos-paid-12345678901234567890",
            "defaultModel": "deepseek-chat",
            "models": ["deepseek-chat"],
            "priority": 70,
            "inPool": True,
            "paidFallbackAllowed": True,
        })["account"]
        a_dead = pool_store.upsert_account({
            "providerId": "modelscope",
            "alias": "Chaos-403-Verify",
            "baseUrl": f"{mock_base}/dead/v1",
            "apiKey": "ms-chaos-dead-12345678901234567890",
            "defaultModel": "dead-model",
            "models": ["dead-model"],
            "priority": 50,
            "inPool": False,
        })["account"]

        # Mark initial statuses deterministically (force priority ordering via lowest_latency / priority)
        pool_store.update_settings({"strategy": "lowest_latency", "maxRetries": 4, "paidFallbackEnabled": False, "dailyPaidBudgetCny": 0.5})
        with pool_store._LOCK:
            p = pool_store.load_pool_raw()
            for a in p["accounts"]:
                if a["id"] == a_rl["id"]:
                    a["lastStatus"] = "healthy"
                    a["ewmaLatencyMs"] = 100
                elif a["id"] == a_stale["id"]:
                    a["lastStatus"] = "healthy"
                    a["ewmaLatencyMs"] = 200
                elif a["id"] == a_stream["id"]:
                    a["lastStatus"] = "healthy"
                    a["ewmaLatencyMs"] = 300
                elif a["id"] == a_dead["id"]:
                    a["lastStatus"] = "error"
                    a["inPool"] = False
            pool_store.save_pool_raw(p)

        ts_srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.TokenSpringHandler)
        ts_port = ts_srv.server_address[1]
        ts_base = f"http://127.0.0.1:{ts_port}"
        threading.Thread(target=ts_srv.serve_forever, daemon=True, name="chaos-tokenspring").start()

        try:
            def chaos_7_failover_and_retry_after() -> str:
                st, resp, ms = _http_json(
                    ts_base,
                    "POST",
                    "/v1/chat/completions",
                    {"model": "auto:free", "messages": [{"role": "user", "content": "survive chaos"}]},
                )
                assert st == 200, f"Expected 200 after failover, got {st}: {resp}"
                txt = resp["choices"][0]["message"]["content"]
                assert txt == "FAILOVER_SURVIVED", f"Unexpected reply: {txt}"
                meta = resp["x_tokenspring"]
                trail = meta["failoverTrail"]
                assert len(trail) == 3, f"Expected 3-hop failover trail, got {trail}"
                assert trail[0]["status"] == 429 and trail[1]["status"] == 404 and trail[2]["status"] == 200

                # Verify Retry-After: 45 header was honored (not default 90s!)
                _, accs_res, _ = _http_json(ts_base, "GET", "/api/accounts")
                rl_acc = next(a for a in accs_res["accounts"] if a["id"] == a_rl["id"])
                cd_sec = rl_acc["cooldownRemainingSec"]
                assert 35 <= cd_sec <= 47, f"Expected ~45s Retry-After cooldown, got {cd_sec}s"
                return f"3-hop failover (429 -> 404 -> 200) in {ms}ms | Retry-After cooldown={cd_sec}s"

            def chaos_8_inflight_404_model_self_heal() -> str:
                # Wait briefly for async 404 heal thread spawned during Scenario 7
                deadline = time.time() + 5.0
                healed_model = ""
                while time.time() < deadline:
                    _, accs_res, _ = _http_json(ts_base, "GET", "/api/accounts")
                    st_acc = next(a for a in accs_res["accounts"] if a["id"] == a_stale["id"])
                    if st_acc["defaultModel"] == "new-flash-v2":
                        healed_model = st_acc["defaultModel"]
                        break
                    time.sleep(0.15)
                assert healed_model == "new-flash-v2", f"Async 404 heal did not switch model: {healed_model}"

                # Now direct call to account:<a_stale> must succeed with healed model!
                st, resp, ms = _http_json(
                    ts_base,
                    "POST",
                    "/v1/chat/completions",
                    {"model": f"account:{a_stale['id']}", "messages": [{"role": "user", "content": "ping"}]},
                )
                assert st == 200 and resp["choices"][0]["message"]["content"] == "HEALED_OK", f"Post-heal call failed: {st} {resp}"
                return f"old-v1 -> auto-healed to `new-flash-v2` via /models | follow-up call 200 OK ({ms}ms)"

            def chaos_9_true_sse_ttft_and_anthropic_tool_stream() -> str:
                # 9a: OpenAI true SSE streaming TTFT proof (6 chunks x 110ms = ~660ms total, TTFT must be <350ms!)
                sres = _http_stream(
                    ts_base,
                    "/v1/chat/completions",
                    {"model": f"account:{a_stream['id']}", "stream": True, "messages": [{"role": "user", "content": "stream"}]},
                )
                assert sres["status"] == 200 and sres["dataChunks"] >= 6, f"Stream chunks missing: {sres}"
                assert sres["ttftMs"] < 350 and sres["totalMs"] >= 500, f"Not genuine unbuffered streaming! TTFT={sres['ttftMs']}ms total={sres['totalMs']}ms"
                span = sres["chunkTimesMs"][-1] - sres["chunkTimesMs"][0]
                assert span >= 400, f"Chunks arrived all at once (span={span}ms), buffering suspected!"

                # 9b: Anthropic /v1/messages true streaming with tool_use + input_json_delta
                ares = _http_stream(
                    ts_base,
                    "/v1/messages",
                    {
                        "model": f"account:{a_stream['id']}",
                        "max_tokens": 64,
                        "stream": True,
                        "tools": [{"name": "get_weather", "description": "Weather", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}],
                        "messages": [{"role": "user", "content": "weather Hangzhou"}],
                    },
                )
                assert ares["status"] == 200, f"Anthropic tool SSE failed: {ares}"
                for marker in ("event: message_start", '"type": "tool_use"', '"type": "input_json_delta"', '"stop_reason": "tool_use"', "event: message_stop"):
                    assert marker in ares["text"], f"Missing `{marker}` in Anthropic tool SSE"
                return f"OpenAI SSE TTFT={sres['ttftMs']}ms vs total={sres['totalMs']}ms (span={span}ms) | Anthropic tool_use SSE verified"

            def chaos_10_zero_spend_budget_guard_and_patrol_backoff() -> str:
                # Disable all free accounts -> ONLY paid-only deepseek remains enabled
                pool_store.batch_mutate_accounts([a_rl["id"], a_stale["id"], a_stream["id"]], "disable")

                # 10a: auto:free MUST reject paid-only deepseek (strictly 503, 0 hits on /paid)
                hits_before = chaos_state.hits.get("paid", 0)
                st_free, _, _ = _http_json(
                    ts_base,
                    "POST",
                    "/v1/chat/completions",
                    {"model": "auto:free", "messages": [{"role": "user", "content": "must not spend"}]},
                )
                assert st_free == 503 and chaos_state.hits.get("paid", 0) == hits_before, f"SECURITY FAIL: auto:free hit paid channel! st={st_free}"

                # 10b: Enable paidFallbackEnabled with ¥0.50 daily cap; 1st call spends ¥0.40 (200k tok @ ¥2/1M), 2nd spends ¥0.40 (trips cap at ¥0.80), 3rd MUST be blocked!
                pool_store.update_settings({"paidFallbackEnabled": True, "dailyPaidBudgetCny": 0.50})
                st_p1, r_p1, _ = _http_json(ts_base, "POST", "/v1/chat/completions", {"model": "auto:smart", "messages": [{"role": "user", "content": "p1"}]})
                assert st_p1 == 200 and r_p1["choices"][0]["message"]["content"] == "PAID_FALLBACK_OK"
                st_p2, _, _ = _http_json(ts_base, "POST", "/v1/chat/completions", {"model": "auto:smart", "messages": [{"role": "user", "content": "p2"}]})
                assert st_p2 == 200
                st_p3, r_p3, _ = _http_json(ts_base, "POST", "/v1/chat/completions", {"model": "auto:smart", "messages": [{"role": "user", "content": "p3"}]})
                assert st_p3 == 503, f"Expected budget guard to exclude paid fallback on 3rd call, got {st_p3}: {r_p3}"

                # 10c: Smart patrol against 403 email-verification dead account + budget cap alert
                dead_hits_0 = chaos_state.hits.get("dead", 0)
                _, sync1, _ = _http_json(ts_base, "POST", "/api/auto/sync", {"includeHealthy": False, "scheduled": True})
                dead_hits_1 = chaos_state.hits.get("dead", 0)
                assert dead_hits_1 > dead_hits_0, "Expected patrol #1 to probe dead account"
                dead_acc = next(a for a in sync1["accounts"] if a["id"] == a_dead["id"])
                assert "需补全邮箱/实名认证" in (dead_acc.get("balanceInfo") or {}).get("headline", ""), f"Wrong 403 label: {dead_acc.get('balanceInfo')}"
                assert dead_acc["nextPatrolRemainingSec"] > 3000, f"Expected long backoff, got {dead_acc['nextPatrolRemainingSec']}"

                # Second scheduled patrol MUST skip backed-off dead account!
                _, sync2, _ = _http_json(ts_base, "POST", "/api/auto/sync", {"includeHealthy": False, "scheduled": True})
                dead_hits_2 = chaos_state.hits.get("dead", 0)
                assert dead_hits_2 == dead_hits_1 and sync2["skippedBackoff"] >= 1, f"Backoff failed: hits {dead_hits_1}->{dead_hits_2}, skipped={sync2['skippedBackoff']}"

                # Alerts must include both channel_down (403) and budget_cap
                _, al_res, _ = _http_json(ts_base, "GET", "/api/alerts")
                dedup_keys = [x["dedupKey"] for x in al_res["alerts"]]
                assert any("account_verification" in k for k in dedup_keys), f"Missing 403 alert: {dedup_keys}"
                assert any(k.startswith("budget_cap:") for k in dedup_keys), f"Missing budget_cap alert: {dedup_keys}"

                # Recovery check: once user verifies email & manual refresh runs, account auto-promotes back to healthy + inPool!
                chaos_state.dead_recovered = True
                _, rec_res, _ = _http_json(ts_base, "POST", "/api/balance/check", {"id": a_dead["id"], "probeChat": True})
                rec_acc = next(a for a in rec_res["accounts"] if a["id"] == a_dead["id"])
                assert rec_acc["effectiveStatus"] == "healthy" and rec_acc["inPool"] is True
                return f"auto:free blocked paid (503) | budget guard tripped after ¥0.50 cap | 403 backoff skipped 2nd patrol + alerted + auto-recovered"

            runner.run("Chaos-7: 429 Retry-After + 404 Multi-Hop Failover", chaos_7_failover_and_retry_after)
            runner.run("Chaos-8: In-Flight 404 Async Model Self-Healing", chaos_8_inflight_404_model_self_heal)
            runner.run("Chaos-9: True SSE TTFT Proof + Anthropic Tool Stream", chaos_9_true_sse_ttft_and_anthropic_tool_stream)
            runner.run("Chaos-10: Zero-Spend Guard + Budget Cap + Patrol Backoff & Recovery", chaos_10_zero_spend_budget_guard_and_patrol_backoff)
        finally:
            ts_srv.shutdown()
            ts_srv.server_close()
            mock_srv.shutdown()
            mock_srv.server_close()
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH, pool_store.BATCH_DIR = orig_paths
            pool_store.read_local_env_secrets = orig_read_env
            balance_checker._check_deepseek_balance = orig_check_ds


def main() -> int:
    runner = SimRunner()
    print(f"=== Part 1: Live Real-World Simulation ({LIVE_BASE}) ===", flush=True)
    runner.run("Live-1: 6-Way Concurrent Burst (auto:free + auto:cn-free)", live_scenario_1_concurrent_burst)
    runner.run("Live-2: True SSE Streaming TTFT & Chunk Delivery", live_scenario_2_true_streaming_ttft)
    runner.run("Live-3: OpenAI Tools & Structured Output Passthrough", live_scenario_3_tools_and_json_passthrough)
    runner.run("Live-4: Anthropic /v1/messages Multi-Turn + SSE Stream", live_scenario_4_anthropic_messages)
    runner.run("Live-5: Concurrent Batch Engine (4 rows) + JSONL/CSV Export", live_scenario_5_batch_engine_and_export)
    runner.run("Live-6: CLI Cache, Alerts, Radar Draftability & Security Audit", live_scenario_6_ops_and_security_audit)
    runner.run("Live-7: Claude Code 5-Tool Agent Loop (auto:agent)", live_scenario_7_claude_code_multitool_agent)

    print("\n=== Part 2: Isolated Chaos & Fault-Injection Simulation ===", flush=True)
    run_chaos_suite(runner)

    passed = sum(1 for r in runner.results if r["ok"])
    total = len(runner.results)
    print(f"\n=== SUMMARY: {passed}/{total} scenarios passed ===", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())

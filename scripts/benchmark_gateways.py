#!/usr/bin/env python3
"""
TokenSpring Gateway Head-to-Head Benchmark (Python stdlib vs Rust Axum)
=======================================================================
Spawns an isolated local mock OpenAI upstream (JSON + SSE) and temporary pool data
so measurements reflect pure gateway overhead with zero external network jitter.

Usage:
  python3 scripts/benchmark_gateways.py
  python3 scripts/benchmark_gateways.py --requests 200 --concurrency 16 --json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parent.parent
RUST_BIN = PROJECT_DIR / "rust-gateway" / "target" / "release" / "tokenspring-gateway"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get_rss_mb(pid: int) -> float:
    try:
        out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
        kb = int(out)
        return round(kb / 1024.0, 2)
    except Exception:
        return 0.0


class _MockUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            body = {}
        if body.get("stream"):
            chunks = (
                b'data: {"id":"cmpl-bench","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
                b'data: {"id":"cmpl-bench","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"Token"}}]}\n\n'
                b'data: {"id":"cmpl-bench","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"Spring "}}]}\n\n'
                b'data: {"id":"cmpl-bench","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"fast!"}}]}\n\n'
                b'data: {"id":"cmpl-bench","object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":8,"completion_tokens":4,"total_tokens":12}}\n\n'
                b"data: [DONE]\n\n"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(chunks)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(chunks)
            return

        payload = json.dumps(
            {
                "id": "chatcmpl-bench",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model", "bench-model"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.wfile.write(payload)


def _wait_health(port: int, timeout: float = 10.0) -> float:
    t0 = time.perf_counter()
    deadline = t0 + timeout
    while time.perf_counter() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status == 200:
                return (time.perf_counter() - t0) * 1000.0
        except Exception:
            time.sleep(0.01)
    raise RuntimeError(f"Gateway on port {port} failed to become healthy within {timeout}s")


def _bench_endpoint(port: int, *, total: int, concurrency: int, stream: bool) -> dict[str, Any]:
    payload = json.dumps(
        {
            "model": "auto:free",
            "stream": stream,
            "messages": [{"role": "user", "content": "benchmark ping"}],
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}

    def _one(_: int) -> tuple[bool, float]:
        t0 = time.perf_counter()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15.0)
        try:
            conn.request("POST", "/v1/chat/completions", body=payload, headers=headers)
            resp = conn.getresponse()
            if stream:
                first_ms = 0.0
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    if first_ms == 0.0 and line.strip():
                        first_ms = (time.perf_counter() - t0) * 1000.0
                return resp.status == 200, first_ms or ((time.perf_counter() - t0) * 1000.0)
            resp.read()
            return resp.status == 200, (time.perf_counter() - t0) * 1000.0
        except Exception:
            return False, (time.perf_counter() - t0) * 1000.0
        finally:
            conn.close()

    # Warm up connection pools
    for _ in range(min(6, concurrency)):
        _one(0)

    t_start = time.perf_counter()
    latencies: list[float] = []
    ok_count = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as ex:
        for ok, ms in ex.map(_one, range(total)):
            if ok:
                ok_count += 1
                latencies.append(ms)
    wall = max(0.001, time.perf_counter() - t_start)
    latencies.sort()
    p50 = statistics.median(latencies) if latencies else 0.0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    p99 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.99))] if latencies else 0.0
    return {
        "ok": ok_count,
        "total": total,
        "rps": round(ok_count / wall, 1),
        "p50Ms": round(p50, 2),
        "p95Ms": round(p95, 2),
        "p99Ms": round(p99, 2),
    }


def _make_temp_pool(tmp_dir: Path, upstream_port: int) -> None:
    accounts = []
    for idx in range(1, 4):
        accounts.append(
            {
                "id": f"bench_{idx}",
                "providerId": "modelscope",
                "providerName": f"MockFree #{idx}",
                "alias": f"MockFree #{idx}",
                "region": "cn",
                "cnDirect": True,
                "baseUrl": f"http://127.0.0.1:{upstream_port}/v1",
                "apiKey": f"ms-bench-key-{idx}",
                "defaultModel": "Qwen/Qwen4-35B-A3B",
                "models": ["Qwen/Qwen4-35B-A3B"],
                "dailyLimit": 100000,
                "rpmLimit": 60000,
                "priority": 90,
                "enabled": True,
                "inPool": True,
                "capabilities": ["chat", "coding", "tools", "agent"],
                "lastStatus": "healthy",
                "ewmaLatencyMs": 10,
            }
        )
    (tmp_dir / "pool.json").write_text(
        json.dumps({"schemaVersion": 1, "accounts": accounts}, indent=2),
        encoding="utf-8",
    )
    (tmp_dir / "settings.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "gatewayEnabled": True,
                "requireAuth": False,
                "strategy": "priority_round_robin",
                "maxGlobalInFlight": 64,
                "maxQueueDepth": 256,
                "minModelQualityTier": "A",
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def _run_target(name: str, cmd: list[str], env: dict[str, str], port: int, *, reqs: int, stream_reqs: int, conc: int) -> dict[str, Any]:
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        cold_ms = round(_wait_health(port), 1)
        time.sleep(0.25)
        idle_rss = _get_rss_mb(proc.pid)
        json_res = _bench_endpoint(port, total=reqs, concurrency=conc, stream=False)
        sse_res = _bench_endpoint(port, total=stream_reqs, concurrency=conc, stream=True)
        load_rss = _get_rss_mb(proc.pid)
        return {
            "name": name,
            "coldStartMs": cold_ms,
            "idleRssMb": idle_rss,
            "loadRssMb": load_rss,
            "json": json_res,
            "sse": sse_res,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark TokenSpring Python vs Rust gateways")
    ap.add_argument("--requests", type=int, default=200)
    ap.add_argument("--stream-requests", type=int, default=120)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    up_port = _free_port()
    upstream = ThreadingHTTPServer(("127.0.0.1", up_port), _MockUpstreamHandler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()

    results: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryDirectory(prefix="tokenspring-bench-") as td:
            data_dir = Path(td)
            _make_temp_pool(data_dir, up_port)

            py_port = _free_port()
            py_env = {**os.environ, "TOKENSPRING_DATA_DIR": str(data_dir)}
            results.append(
                _run_target(
                    "Python (stdlib + Keep-Alive)",
                    [sys.executable, str(PROJECT_DIR / "serve.py"), "--host", "127.0.0.1", "--port", str(py_port)],
                    py_env,
                    py_port,
                    reqs=args.requests,
                    stream_reqs=args.stream_requests,
                    conc=args.concurrency,
                )
            )

            if RUST_BIN.is_file():
                rs_port = _free_port()
                rs_env = {**os.environ, "TOKENSPRING_DATA_DIR": str(data_dir)}
                rs_res = _run_target(
                    "Rust (Axum + Reqwest HTTP/2)",
                    [str(RUST_BIN), "--host", "127.0.0.1", "--port", str(rs_port), "--data-dir", str(data_dir)],
                    rs_env,
                    rs_port,
                    reqs=args.requests,
                    stream_reqs=args.stream_requests,
                    conc=args.concurrency,
                )
                rs_res["binarySizeMb"] = round(RUST_BIN.stat().st_size / (1024 * 1024), 2)
                results.append(rs_res)
    finally:
        upstream.shutdown()
        upstream.server_close()

    if args.json:
        print(json.dumps({"results": results}, ensure_ascii=False, indent=2))
        return 0

    print("\n| Engine | Binary | Cold Start | Idle RSS | Load RSS | JSON RPS | JSON p50 / p99 | SSE RPS | SSE TTFT p50 / p99 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in results:
        bsz = f"{r['binarySizeMb']} MB" if "binarySizeMb" in r else "Python 3.10+"
        j = r["json"]
        s = r["sse"]
        print(
            f"| {r['name']} | {bsz} | {r['coldStartMs']} ms | {r['idleRssMb']} MB | {r['loadRssMb']} MB "
            f"| {j['rps']} req/s | {j['p50Ms']} / {j['p99Ms']} ms | {s['rps']} req/s | {s['p50Ms']} / {s['p99Ms']} ms |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

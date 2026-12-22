#!/usr/bin/env python3
"""
End-to-end live verification script for standalone TokenSpring (:8789).
Checks:
  - /health, /v1/models, /llms.txt, /api/accounts (zero plaintext apiKey)
  - /api/bootstrap, /api/alerts, /api/radar/overview, /api/cli/status (TTL cache)
  - Live non-streaming /v1/chat/completions (`auto:free`)
  - Live true-streaming SSE /v1/chat/completions (`auto:cn-free`, verifies X-TokenSpring-* headers + [DONE])
  - Live Anthropic-compatible /v1/messages (both non-stream and true SSE streaming)
  - Optional `--all-channels`: concurrently benchmarks every enabled in-pool channel
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8789"


def get_json(path: str, timeout: int = 15) -> dict:
    with urllib.request.urlopen(f"{BASE}{path}", timeout=timeout) as r:
        assert r.status == 200, f"GET {path} -> HTTP {r.status}"
        return json.loads(r.read().decode("utf-8"))


def post_json(path: str, payload: dict, *, headers: dict[str, str] | None = None, timeout: int = 30) -> tuple[int, dict, dict[str, str]]:
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        rh = {k.lower(): v for k, v in r.headers.items()}
        return int(r.status), json.loads(r.read().decode("utf-8")), rh


def benchmark_all_channels(accounts: list[dict]) -> int:
    in_pool = [a for a in accounts if a.get("enabled") and a.get("inPool")]
    print(f"\n=== Benchmarking {len(in_pool)} in-pool channels concurrently ===")

    def _probe(acc: dict) -> dict:
        t0 = time.time()
        try:
            st, res, _ = post_json("/api/accounts/probe", {"accountId": acc["id"]}, timeout=25)
            return {
                "providerId": acc["providerId"],
                "model": res.get("model") or acc.get("defaultModel"),
                "ok": bool(res.get("ok")),
                "latencyMs": int(res.get("latencyMs") or (time.time() - t0) * 1000),
                "error": str(res.get("error") or "")[:90],
            }
        except Exception as exc:
            return {
                "providerId": acc["providerId"],
                "model": acc.get("defaultModel"),
                "ok": False,
                "latencyMs": int((time.time() - t0) * 1000),
                "error": str(exc)[:90],
            }

    rows: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(in_pool)))) as ex:
        rows = list(ex.map(_probe, in_pool))
    rows.sort(key=lambda r: (not r["ok"], r["latencyMs"]))
    ok_n = sum(1 for r in rows if r["ok"])
    for r in rows:
        mark = "OK  " if r["ok"] else "FAIL"
        print(f"  [{mark}] {r['providerId']:22s} {r['latencyMs']:5d}ms  {r['model']:38s}  {r['error']}")
    print(f"Benchmark summary: {ok_n}/{len(rows)} channels online")
    return 0 if ok_n > 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="TokenSpring E2E Verification")
    ap.add_argument("--all-channels", action="store_true", help="Concurrently probe every in-pool channel")
    args = ap.parse_args()

    health = get_json("/health")
    assert health.get("ok"), f"Health failed: {health}"
    summary = health.get("summary") or {}
    print(f"[OK] /health -> inPool={summary.get('inPoolAccounts')} healthy={summary.get('healthyAccounts')} cap={summary.get('remainingCapacity')}/{summary.get('dailyCapacity')} proxy={health.get('proxy')}")

    models = get_json("/v1/models")
    m_ids = [m.get("id") for m in models.get("data") or []]
    assert "auto:free" in m_ids and "auto:cn-free" in m_ids, f"Missing virtual models: {m_ids}"
    print(f"[OK] /v1/models -> {len(m_ids)} models exposed")

    with urllib.request.urlopen(f"{BASE}/llms.txt", timeout=10) as r:
        llms = r.read().decode("utf-8")
    assert "TokenSpring" in llms and "/v1/messages" in llms
    print(f"[OK] /llms.txt -> {len(llms)} bytes (includes /v1/messages)")

    # Verify zero plaintext keys leaked by /api/accounts & /api/bootstrap
    accs = get_json("/api/accounts")
    raw_dump = json.dumps(accs)
    assert '"apiKey"' not in raw_dump, "SECURITY FAIL: apiKey leaked in /api/accounts!"
    acc_list = accs.get("accounts") or []
    print(f"[OK] /api/accounts -> {len(acc_list)} accounts (zero plaintext apiKey)")

    boot = get_json("/api/bootstrap")
    assert boot.get("ok") and '"apiKey"' not in json.dumps(boot.get("accounts") or []), "Bootstrap leak or error"
    print(f"[OK] /api/bootstrap -> {len(boot.get('presets') or [])} presets loaded")

    radar = get_json("/api/radar/overview")
    assert radar.get("ok") is True
    print(f"[OK] /api/radar/overview -> {len(radar.get('providers') or [])} radar providers")

    al = get_json("/api/alerts")
    assert al.get("ok") and isinstance(al.get("alerts"), list)
    print(f"[OK] /api/alerts -> {len(al['alerts'])} recorded alerts")

    # Verify /api/cli/status responds fast (parallel + TTL cache)
    t0 = time.time()
    cli1 = get_json("/api/cli/status", timeout=8)
    ms1 = int((time.time() - t0) * 1000)
    t1 = time.time()
    cli2 = get_json("/api/cli/status", timeout=5)
    ms2 = int((time.time() - t1) * 1000)
    assert cli1.get("ok") and cli2.get("cached") is True and ms2 < 500
    print(f"[OK] /api/cli/status -> {len(cli1.get('items') or [])} CLIs (first={ms1}ms, cached={ms2}ms)")

    # Live non-stream call via auto:free
    t0 = time.time()
    _, resp, _ = post_json("/v1/chat/completions", {
        "model": "auto:free",
        "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        "max_tokens": 64,
        "temperature": 0,
    })
    ms = int((time.time() - t0) * 1000)
    meta = resp.get("x_tokenspring") or {}
    assert meta.get("providerId"), f"Missing x_tokenspring metadata: {resp}"
    print(f"[OK] /v1/chat/completions (auto:free) -> {meta.get('providerId')}/{meta.get('actualModel')} in {ms}ms")

    # Live true SSE streaming call (verifies X-TokenSpring-* headers + [DONE])
    t0 = time.time()
    sreq = urllib.request.Request(
        f"{BASE}/v1/chat/completions",
        data=json.dumps({
            "model": "auto:cn-free",
            "stream": True,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
            "max_tokens": 64,
            "temperature": 0,
        }).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(sreq, timeout=30) as sr:
        ctype = str(sr.headers.get("Content-Type") or "")
        s_prov = str(sr.headers.get("X-TokenSpring-Provider") or "")
        s_model = str(sr.headers.get("X-TokenSpring-Model") or "")
        assert "text/event-stream" in ctype, f"Expected SSE content-type, got {ctype}"
        assert s_prov and s_model, f"Missing X-TokenSpring streaming route headers: prov={s_prov!r} model={s_model!r}"
        sbody = sr.read().decode("utf-8", errors="replace")
    assert "data: [DONE]" in sbody, f"Missing [DONE] in SSE stream: {sbody[:160]}"
    print(f"[OK] /v1/chat/completions (stream=true) -> {s_prov}/{s_model} ({len(sbody)} bytes SSE in {int((time.time()-t0)*1000)}ms)")

    # Live Anthropic-compatible /v1/messages (non-stream)
    t0 = time.time()
    _, aresp, _ = post_json(
        "/v1/messages",
        {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        },
        headers={"anthropic-version": "2023-06-01"},
    )
    assert aresp.get("type") == "message" and isinstance(aresp.get("content"), list)
    ameta = aresp.get("x_tokenspring") or {}
    print(f"[OK] /v1/messages (Anthropic) -> {ameta.get('providerId')}/{ameta.get('actualModel')} in {int((time.time()-t0)*1000)}ms")

    # Live Anthropic-compatible /v1/messages (true SSE streaming)
    t0 = time.time()
    asreq = urllib.request.Request(
        f"{BASE}/v1/messages",
        data=json.dumps({
            "model": "auto:cn-free",
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        }).encode("utf-8"),
        headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01"},
    )
    with urllib.request.urlopen(asreq, timeout=30) as asr:
        actype = str(asr.headers.get("Content-Type") or "")
        aprov = str(asr.headers.get("X-TokenSpring-Provider") or "")
        amodel = str(asr.headers.get("X-TokenSpring-Model") or "")
        assert "text/event-stream" in actype, f"Expected Anthropic SSE, got {actype}"
        assert aprov and amodel, f"Missing Anthropic streaming route headers: {aprov!r}/{amodel!r}"
        asbody = asr.read().decode("utf-8", errors="replace")
    assert "event: message_start" in asbody and "event: message_stop" in asbody, f"Incomplete Anthropic SSE: {asbody[:200]}"
    print(f"[OK] /v1/messages (Anthropic stream=true) -> {aprov}/{amodel} ({len(asbody)} bytes SSE in {int((time.time()-t0)*1000)}ms)")

    if args.all_channels:
        return benchmark_all_channels(acc_list)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

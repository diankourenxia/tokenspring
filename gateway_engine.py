#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — OpenAI-Compatible Pooling Gateway, Failover & Batch Engine
==================================================================================
Provides:
  - Virtual smart routing (`auto:free`, `auto:cn-free`, `auto:global-free`,
    `auto:coding-free`, `auto:vision-free`, `account:<id>`, `<provider>/<model>`)
  - Multi-key rotation + automatic 429/5xx cooldown & instant failover
  - Real minimal-token live channel probing (single + concurrent batch probe)
  - Concurrent Batch Prompt Runner (up to 500 rows, auto-failover across pool,
    progress tracking, cancel support, JSONL/CSV export)
  - Multi-Model Side-by-Side Arena (fan-out 1 prompt to N free models in parallel)
"""
from __future__ import annotations

import atexit
import concurrent.futures
import fnmatch
import http.client
import io
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

import model_quality
import pool_store
import scheduler

_SSL_CTX = ssl.create_default_context()


class _PooledHTTPResponse:
    """urllib-compatible context-managed wrapper over http.client.HTTPResponse that returns clean sockets to pool."""

    def __init__(self, pool: "_PooledDirectOpener", key: tuple[str, str, int], conn: http.client.HTTPConnection, resp: http.client.HTTPResponse) -> None:
        self._pool = pool
        self._key = key
        self._conn = conn
        self._resp = resp
        self.status = int(resp.status)
        self.reason = resp.reason
        self.headers = resp.headers
        self._released = False

    def read(self, amt: int | None = None) -> bytes:
        return self._resp.read(amt)

    def readline(self, limit: int = -1) -> bytes:
        return self._resp.readline(limit)

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            reusable = (
                self._resp.isclosed()
                and not self._resp.will_close
                and self._conn.sock is not None
            )
            if reusable:
                self._pool._release(self._key, self._conn)
                return
        except Exception:
            pass
        try:
            self._resp.close()
        except Exception:
            pass
        try:
            self._conn.close()
        except Exception:
            pass

    def __enter__(self) -> "_PooledHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            # Force-close socket on consumer error / mid-stream abort
            self._released = True
            try:
                self._resp.close()
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass
            return
        self.close()


class _PooledDirectOpener:
    """Zero-dependency HTTP/1.1 Keep-Alive connection pool for direct upstream calls.
    Drop-in compatible with urllib.request.OpenerDirector.open(req, timeout=...).
    Eliminates repeated TCP + TLS handshakes (~150-400ms saved per request on overseas hosts).
    """

    def __init__(self, ssl_ctx: ssl.SSLContext, *, max_idle_per_host: int = 8, idle_ttl_sec: float = 45.0) -> None:
        self._ssl_ctx = ssl_ctx
        self._max_idle = max_idle_per_host
        self._idle_ttl = idle_ttl_sec
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, str, int], deque[tuple[http.client.HTTPConnection, float]]] = {}
        self._hits = 0
        self._misses = 0
        self._retries = 0

    def close_all(self) -> None:
        with self._lock:
            for q in self._idle.values():
                while q:
                    conn, _ = q.popleft()
                    try:
                        conn.close()
                    except Exception:
                        pass
            self._idle.clear()

    def stats(self) -> dict[str, int]:
        with self._lock:
            idle_count = sum(len(q) for q in self._idle.values())
            return {
                "keepAliveHits": self._hits,
                "freshConnects": self._misses,
                "staleRetries": self._retries,
                "idleSockets": idle_count,
                "pooledHosts": len([k for k, q in self._idle.items() if q]),
            }

    def _acquire(self, key: tuple[str, str, int], timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        now = time.monotonic()
        with self._lock:
            q = self._idle.get(key)
            while q:
                conn, ts = q.pop()
                if (now - ts) <= self._idle_ttl and conn.sock is not None:
                    self._hits += 1
                    try:
                        conn.timeout = timeout
                        conn.sock.settimeout(timeout)
                    except OSError:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        continue
                    return conn, True
                try:
                    conn.close()
                except Exception:
                    pass
            self._misses += 1
        scheme, host, port = key
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl_ctx), False
        return http.client.HTTPConnection(host, port, timeout=timeout), False

    def _release(self, key: tuple[str, str, int], conn: http.client.HTTPConnection) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._idle.setdefault(key, deque())
            while len(q) >= self._max_idle:
                old, _ = q.popleft()
                try:
                    old.close()
                except Exception:
                    pass
            q.append((conn, now))

    def open(self, req: urllib.request.Request | str, timeout: float = 45.0) -> _PooledHTTPResponse:
        if isinstance(req, str):
            req = urllib.request.Request(req)
        url = req.full_url
        parsed = urllib.parse.urlsplit(url)
        scheme = (parsed.scheme or "https").lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        method = req.get_method()
        body = req.data
        headers = {k: v for k, v in req.header_items()}
        headers.setdefault("Connection", "keep-alive")
        if body is not None and not any(k.lower() == "content-length" for k in headers):
            headers["Content-Length"] = str(len(body))
        key = (scheme, host, port)

        last_exc: Exception | None = None
        for attempt in range(2):
            conn, reused = self._acquire(key, timeout=float(timeout))
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                if resp.status >= 400:
                    err_body = resp.read()
                    err_hdrs = resp.headers
                    err_status = int(resp.status)
                    err_reason = resp.reason
                    if resp.isclosed() and not resp.will_close and conn.sock is not None:
                        self._release(key, conn)
                    else:
                        conn.close()
                    raise urllib.error.HTTPError(url, err_status, err_reason, err_hdrs, io.BytesIO(err_body))
                return _PooledHTTPResponse(self, key, conn, resp)
            except urllib.error.HTTPError:
                raise
            except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError, BrokenPipeError, OSError) as exc:
                try:
                    conn.close()
                except Exception:
                    pass
                last_exc = exc
                if reused and attempt == 0:
                    with self._lock:
                        self._retries += 1
                    continue
                raise urllib.error.URLError(exc) from exc
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise
        raise urllib.error.URLError(last_exc or OSError("connection failed"))


_DIRECT_OPENER = _PooledDirectOpener(_SSL_CTX)
atexit.register(_DIRECT_OPENER.close_all)


def get_connection_pool_stats() -> dict[str, int]:
    return _DIRECT_OPENER.stats()
_RR_LOCK = threading.Lock()
_RR_COUNTER = 0
_MODEL_RR_MAP: dict[str, int] = {}
_PROXY_CACHE: tuple[float, str | None] = (0.0, None)

# Safe single-request input token ceiling per provider so huge prompts skip tight-TPM/small-window channels
PROVIDER_SAFE_INPUT_TOKENS: dict[str, int] = {
    "groq": 5000,
    "siliconflow": 12000,
    "ovhcloud-ai-endpoints": 16000,
    "pollinations": 24000,
    "zhipu": 24000,
    "cerebras": 24000,
    "mistral": 32000,
    "blockrun": 64000,
    "modelscope": 64000,
    "openrouter": 96000,
    "nvidia-nim": 96000,
    "kilo-code": 96000,
    "dashscope": 120000,
    "volcengine-ark": 120000,
    "tencent-tokenhub": 120000,
    "gemini": 900000,
}

_NON_CHAT_ROTATE_RE = re.compile(
    r"(seedream|seedance|image|video|audio|tts|asr|embed|rerank|realtime|whisper|3d|cogvideo|vl-|\bvl\b|4v)",
    re.IGNORECASE,
)


def _estimate_request_tokens(messages: list[dict[str, Any]], extra_params: dict[str, Any] | None = None) -> int:
    """Fast zero-dependency token estimator (chars / 2.5 works well across CJK + English + tool schemas)."""
    chars = 0
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") == "text":
                    chars += len(str(part.get("text") or ""))
                elif isinstance(part, str):
                    chars += len(part)
        if m.get("tool_calls"):
            try:
                chars += len(json.dumps(m["tool_calls"], ensure_ascii=False))
            except Exception:
                pass
    if extra_params and extra_params.get("tools"):
        try:
            chars += len(json.dumps(extra_params["tools"], ensure_ascii=False))
        except Exception:
            pass
    return max(1, int(chars / 2.5))


def _pick_live_model_for_account(
    acc: dict[str, Any],
    *,
    agent_only: bool = False,
    rotate: bool = False,
    now_ts: float | None = None,
    min_tier: str = "",
    blocked_patterns: list[str] | None = None,
    strict_quality: bool = False,
) -> str:
    """Select an active non-exhausted model for an account, filtering out weak/blocked models
    and rotating across top quality-ranked sibling models for per-model quota providers.
    """
    pid = str(acc.get("providerId") or "")
    avail = pool_store.get_available_models(acc, now_ts=now_ts)
    if agent_only:
        avail = [m for m in avail if not _is_weak_agent_model(m)]

    # Always strip hard-blocked / C-tier / user-blacklisted models on auto routes
    eff_min = str(min_tier or ("A" if agent_only else "B")).strip().upper()
    ranked = model_quality.rank_models_for_account(
        avail,
        provider_id=pid,
        min_tier=eff_min,
        blocked_patterns=blocked_patterns,
        allow_fallback_to_b=not strict_quality,
    )
    if not ranked:
        if strict_quality:
            return ""
        # Last-resort non-blocked fallback
        non_blocked = [
            m for m in avail
            if not model_quality.classify_model(m, provider_id=pid, blocked_patterns=blocked_patterns)["blocked"]
        ]
        if non_blocked:
            return non_blocked[0]
        return ""

    # For per-model quota/RPM providers, rotate across top quality-passing chat models
    if rotate and acc.get("modelRotation") and pid in pool_store.PER_MODEL_QUOTA_PROVIDERS and len(ranked) > 1:
        chat_avail = [m for m in ranked if not _NON_CHAT_ROTATE_RE.search(m)] or ranked
        pool_slice = chat_avail[:6]
        if len(pool_slice) > 1:
            with _RR_LOCK:
                idx = _MODEL_RR_MAP.get(acc["id"], 0)
                _MODEL_RR_MAP[acc["id"]] = (idx + 1) % len(pool_slice)
            return pool_slice[idx % len(pool_slice)]
    return ranked[0]

_JOBS_LOCK = threading.RLock()
_BATCH_JOBS: dict[str, dict[str, Any]] = {}
_JOB_CANCEL_EVENTS: dict[str, threading.Event] = {}
_HEAL_LOCK = threading.Lock()
_HEALING_ACCOUNTS: set[str] = set()

_PASSTHROUGH_CHAT_FIELDS = (
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "stop",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "max_completion_tokens",
    "n",
    "user",
    "reasoning_effort",
    "modalities",
    "logit_bias",
    "logprobs",
    "top_logprobs",
)

DIRECT_CN_HOSTS = (
    "bigmodel.cn",
    "siliconflow.cn",
    "aliyuncs.com",
    "modelscope.cn",
    "volces.com",
    "moonshot.cn",
    "deepseek.com",
    "minimax.chat",
    "minimaxi.com",
    "baidubce.com",
    "hunyuan.cloud.tencent.com",
    "tencentmaas.com",
    "developer.amd.com.cn",
    "xf-yun.com",
    "sensenova.cn",
    "qnaigc.com",
    "moark.com",
    "longcat.chat",
    "xiaomimimo.com",
    "modelarts-maas.com",
    "yingsuan.top",
    "127.0.0.1",
    "localhost",
)

VIRTUAL_MODELS: list[dict[str, str]] = [
    {"id": "auto:free", "label": "纯免费智能路由（绝不花钱，按质量门槛过滤弱模型 + 429 切号）", "owned_by": "tokenspring"},
    {"id": "auto:strong", "label": "高质量强模型免费池（严格只选 S/A 级主力模型，屏蔽 7B–9B 弱小/异常模型）", "owned_by": "tokenspring"},
    {"id": "auto:daily-free", "label": "纯日清零免费池（仅消耗零点清空通道，绝不碰限时包与付费）", "owned_by": "tokenspring"},
    {"id": "auto:agent", "label": "Agent 强工具调用免费池（高上下文 + 强 Function Calling，剔除小模型）", "owned_by": "tokenspring"},
    {"id": "auto:agent-smart", "label": "Agent 强工具池 + 低价付费兜底（受每日预算限额保护）", "owned_by": "tokenspring"},
    {"id": "auto:smart", "label": "免费优先 + 低价付费余额兜底（受每日预算限额保护）", "owned_by": "tokenspring"},
    {"id": "auto:paid", "label": "已充值的低价付费余额通道（受每日预算限额保护）", "owned_by": "tokenspring"},
    {"id": "auto:cn-free", "label": "国内直连免费池（低延迟免代理）", "owned_by": "tokenspring"},
    {"id": "auto:global-free", "label": "海外免费大模型池（OpenRouter / Gemini / NIM / Groq）", "owned_by": "tokenspring"},
    {"id": "auto:coding-free", "label": "编程专用免费池", "owned_by": "tokenspring"},
    {"id": "auto:vision-free", "label": "多模态视觉免费池", "owned_by": "tokenspring"},
]

# Small / weak tool-calling models excluded from `auto:agent` when stronger channels exist
_WEAK_AGENT_MODEL_RE = re.compile(
    r"(?:(?:^|[-_/])(?:1\.5b|3b|4b|7b|8b|9b)(?:[-_/]|$)|^glm-4-flash$)",
    re.IGNORECASE,
)


def _is_weak_agent_model(model_id: str) -> bool:
    return bool(_WEAK_AGENT_MODEL_RE.search(str(model_id or "").strip()))


def _pick_agent_model(acc: dict[str, Any]) -> str:
    """Pick the best tool-capable non-small model on an account for `auto:agent`."""
    dm = str(acc.get("defaultModel") or "").strip()
    if dm and not _is_weak_agent_model(dm):
        return dm
    for m in acc.get("models") or []:
        ms = str(m or "").strip()
        if ms and not _is_weak_agent_model(ms):
            return ms
    return ""


def _is_agent_capable_account(acc: dict[str, Any]) -> bool:
    caps = set(acc.get("capabilities") or [])
    if "agent" in caps:
        return bool(_pick_agent_model(acc))
    # Custom drop-in channels with explicit `tools` capability and a strong model also qualify
    if acc.get("providerId") not in ("siliconflow", "zhipu", "huggingface", "cloudflare-workers-ai") and "tools" in caps:
        return bool(_pick_agent_model(acc))
    return False


def resolve_model_alias(requested_model: str, all_accs: list[dict[str, Any]] | None = None) -> str:
    """Map foreign client model names (e.g. claude-*, gpt-5*, o3*, codex*) to virtual routes unless literally owned."""
    req = str(requested_model or "auto:free").strip()
    if not req:
        return "auto:free"
    if req.startswith(("auto:", "account:", "provider:")) or req in ("auto", "free") or "::" in req:
        return req
    if all_accs is None:
        all_accs = [a for a in pool_store.load_pool_raw()["accounts"] if a.get("enabled") and a.get("apiKey")]
    # Never override if an enabled account explicitly provides that exact model ID
    for a in all_accs:
        if req == a.get("defaultModel") or req in (a.get("models") or []):
            return req
    settings = pool_store.load_settings()
    aliases = settings.get("modelAliases") or pool_store.DEFAULT_MODEL_ALIASES
    req_low = req.lower()
    for pat, target in aliases.items():
        if fnmatch.fnmatchcase(req_low, str(pat).strip().lower()):
            return str(target).strip()
    return req


def _probe_tcp(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_proxy() -> str | None:
    global _PROXY_CACHE
    now_ts = time.time()
    if now_ts - _PROXY_CACHE[0] < 60:
        return _PROXY_CACHE[1]
    cand = ""
    for k in ("TOKENSPRING_HTTP_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = (os.environ.get(k) or "").strip()
        if v:
            cand = v
            break
    working: str | None = None
    if cand:
        norm = cand.replace("socks5h://", "http://").replace("socks5://", "http://")
        p = urllib.parse.urlparse(norm)
        if p.hostname in ("127.0.0.1", "localhost") and p.port:
            if _probe_tcp(p.hostname, p.port):
                working = norm
        else:
            working = norm
    if not working:
        for host, port in (("127.0.0.1", 10808), ("127.0.0.1", 7890), ("127.0.0.1", 1082)):
            if _probe_tcp(host, port):
                working = f"http://{host}:{port}"
                break
    _PROXY_CACHE = (now_ts, working)
    return working


def _opener_for_url(url: str) -> urllib.request.OpenerDirector:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if any(host == d or host.endswith("." + d) for d in DIRECT_CN_HOSTS):
        return _DIRECT_OPENER
    proxy = resolve_proxy()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
            urllib.request.HTTPSHandler(context=_SSL_CTX),
        )
    return _DIRECT_OPENER


def _chat_endpoint(base_url: str) -> str:
    b = (base_url or "").strip().rstrip("/")
    if b.endswith("/chat/completions"):
        return b
    return f"{b}/chat/completions"


def _parse_duration_sec(val: str) -> float:
    """Parse upstream reset duration strings like '12s', '1m30s', '450ms', or numeric seconds."""
    s = str(val or "").strip().lower()
    if not s:
        return 0.0
    try:
        num = float(s)
        # If it looks like an epoch timestamp (> year 2020), convert to relative delta
        if num > 1_500_000_000:
            return max(0.0, num - time.time())
        return max(0.0, num)
    except ValueError:
        pass
    total = 0.0
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", s):
        v = float(amount)
        if unit == "ms":
            total += v / 1000.0
        elif unit == "s":
            total += v
        elif unit == "m":
            total += v * 60.0
        elif unit == "h":
            total += v * 3600.0
    return total


def _parse_rate_limit_headers(headers: dict[str, str]) -> dict[str, Any]:
    """Extract Retry-After and x-ratelimit-* request quota signals from upstream HTTP headers."""
    hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    retry_after = 0
    if hdrs.get("retry-after"):
        ra = _parse_duration_sec(hdrs["retry-after"])
        if ra > 0:
            retry_after = max(5, min(3600, int(round(ra))))

    rem_req: int | None = None
    for k in ("x-ratelimit-remaining-requests", "ratelimit-remaining", "x-ratelimit-remaining"):
        if hdrs.get(k) is not None and str(hdrs.get(k)).strip().isdigit():
            rem_req = int(str(hdrs[k]).strip())
            break

    reset_at: float | None = None
    for k in ("x-ratelimit-reset-requests", "ratelimit-reset", "x-ratelimit-reset"):
        if hdrs.get(k):
            delta = _parse_duration_sec(hdrs[k])
            if delta > 0:
                reset_at = time.time() + min(3600.0, delta)
                break

    return {
        "retryAfterSec": retry_after,
        "remainingRequests": rem_req,
        "resetAt": reset_at,
    }


def _extract_extra_chat_params(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in _PASSTHROUGH_CHAT_FIELDS:
        if k in payload and payload[k] is not None:
            out[k] = payload[k]
    return out


def _trigger_async_model_heal(account_id: str, *, failed_model: str = "", failed_status: int = 0) -> None:
    """Spawn a deduplicated background model self-heal when a live chat request hits 400/404/410 or per-model 402."""
    settings = pool_store.load_settings()
    if not settings.get("autoHealOnChat404", True):
        return
    with _HEAL_LOCK:
        if account_id in _HEALING_ACCOUNTS:
            return
        _HEALING_ACCOUNTS.add(account_id)

    def _run() -> None:
        try:
            import balance_checker
            balance_checker._auto_heal_account_model(
                account_id,
                failed_model=failed_model,
                failed_status=failed_status,
            )
        except Exception:
            pass
        finally:
            with _HEAL_LOCK:
                _HEALING_ACCOUNTS.discard(account_id)

    threading.Thread(target=_run, daemon=True, name=f"tokenspring-heal-{account_id}").start()


def _build_upstream_request(
    account: dict[str, Any],
    model: str,
    messages: list[dict[str, Any]],
    *,
    stream: bool = False,
    temperature: float | None = None,
    max_tokens: int | None = None,
    top_p: float | None = None,
    extra_params: dict[str, Any] | None = None,
) -> tuple[str, urllib.request.Request]:
    url = _chat_endpoint(account["baseUrl"])
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": bool(stream),
    }
    if temperature is not None:
        body["temperature"] = temperature
    if max_tokens is not None:
        body["max_tokens"] = int(max_tokens)
    if top_p is not None:
        body["top_p"] = top_p
    for ek, ev in (extra_params or {}).items():
        if ek in _PASSTHROUGH_CHAT_FIELDS and ev is not None:
            body[ek] = ev

    api_key = str(account.get("apiKey") or "").strip()
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json" if stream else "application/json",
        "User-Agent": "TokenSpring/1.0",
    }
    if api_key and api_key.lower() not in ("no-key", "none", "keyless"):
        headers["Authorization"] = f"Bearer {api_key}"
    for hk, hv in (account.get("extraHeaders") or {}).items():
        headers[str(hk)] = str(hv)

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    return url, req


def _call_upstream_chat_with_meta(
    account: dict[str, Any],
    model: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    top_p: float | None = None,
    extra_params: dict[str, Any] | None = None,
    timeout: int = 45,
) -> tuple[bool, int, dict[str, Any], str, int, dict[str, Any]]:
    """Execute one OpenAI-compatible chat/completions call and return rate-limit header metadata."""
    url, req = _build_upstream_request(
        account,
        model,
        messages,
        stream=False,
        temperature=temperature,
        max_tokens=max_tokens,
        top_p=top_p,
        extra_params=extra_params,
    )
    opener = _opener_for_url(url)
    t0 = time.time()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(resp.status)
            rl_meta = _parse_rate_limit_headers(dict(resp.headers.items()))
            raw = resp.read().decode("utf-8", errors="replace")
            latency = int((time.time() - t0) * 1000)
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("error"):
                err_obj = parsed["error"]
                msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                return False, status, parsed, str(msg)[:240], latency, rl_meta
            return True, status, parsed, "", latency, rl_meta
    except urllib.error.HTTPError as he:
        latency = int((time.time() - t0) * 1000)
        rl_meta = _parse_rate_limit_headers(dict(he.headers.items()) if he.headers else {})
        try:
            err_body = he.read().decode("utf-8", errors="replace")
        except Exception:
            err_body = str(he.reason)
        msg = err_body[:240]
        try:
            ej = json.loads(err_body)
            if isinstance(ej, dict):
                eo = ej.get("error")
                if isinstance(eo, dict) and eo.get("message"):
                    msg = str(eo["message"])[:240]
                elif ej.get("message"):
                    msg = str(ej["message"])[:240]
        except Exception:
            pass
        return False, int(he.code), {}, f"HTTP {he.code}: {msg}", latency, rl_meta
    except Exception as exc:
        latency = int((time.time() - t0) * 1000)
        return False, 0, {}, str(exc)[:240], latency, {}


def _call_upstream_chat(
    account: dict[str, Any],
    model: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    top_p: float | None = None,
    extra_params: dict[str, Any] | None = None,
    timeout: int = 45,
) -> tuple[bool, int, dict[str, Any], str, int]:
    """Execute one OpenAI-compatible chat/completions call.
    Returns (ok, http_status, response_json, error_text, latency_ms).
    """
    ok, st, parsed, err, lat, _ = _call_upstream_chat_with_meta(
        account,
        model,
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        top_p=top_p,
        extra_params=extra_params,
        timeout=timeout,
    )
    return ok, st, parsed, err, lat


def _extract_reply_and_tokens(resp: dict[str, Any]) -> tuple[str, int, int, int]:
    choices = resp.get("choices") or []
    text = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        text = str(msg.get("content") or "").strip()
        if not text and msg.get("reasoning_content"):
            text = str(msg.get("reasoning_content") or "").strip()
        if not text and msg.get("reasoning"):
            text = str(msg.get("reasoning") or "").strip()
        if not text and isinstance(msg.get("tool_calls"), list) and msg["tool_calls"]:
            names = [str(((tc.get("function") or {}).get("name")) or "tool") for tc in msg["tool_calls"] if isinstance(tc, dict)]
            text = f"[tool_calls: {', '.join(names[:3])}]"
    usage = resp.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    tt = int(usage.get("total_tokens") or (pt + ct))
    return text, pt, ct, tt


def _is_paid_only_provider(provider_id: str) -> bool:
    return pool_store.is_retired_or_paid_provider(provider_id)


def _select_candidates(
    requested_model: str,
    *,
    account_ids: list[str] | None = None,
    strategy: str = "priority_round_robin",
    estimated_tokens: int = 0,
) -> list[tuple[dict[str, Any], str, bool]]:
    """Resolve requested model/route into an ordered list of (account_with_secret, upstream_model, is_paid_fallback)."""
    global _RR_COUNTER
    pool = pool_store.load_pool_raw()
    all_accs = [a for a in pool["accounts"] if a.get("enabled") and a.get("apiKey")]
    if account_ids:
        id_set = set(account_ids)
        all_accs = [a for a in all_accs if a["id"] in id_set]
    now_ts = time.time()

    req = resolve_model_alias(requested_model or "auto:free", all_accs)
    settings_q = pool_store.load_settings()
    min_q_tier = str(settings_q.get("minModelQualityTier") or "A").strip().upper()
    if min_q_tier not in model_quality.VALID_MIN_TIERS:
        min_q_tier = "A"
    blocked_pats = settings_q.get("blockedModelPatterns") or []
    strong_min_tier = "S" if min_q_tier == "S" else "A"

    free_matched: list[tuple[dict[str, Any], str, bool]] = []
    paid_matched: list[tuple[dict[str, Any], str, bool]] = []

    def _collect_auto_free(
        accs_iter: list[dict[str, Any]],
        *,
        target_min_tier: str,
        agent_only: bool = False,
        allow_graceful_b_fallback: bool = True,
    ) -> list[tuple[dict[str, Any], str, bool]]:
        strict_hits: list[tuple[dict[str, Any], str, bool]] = []
        for a in accs_iter:
            m = _pick_live_model_for_account(
                a,
                agent_only=agent_only,
                rotate=True,
                now_ts=now_ts,
                min_tier=target_min_tier,
                blocked_patterns=blocked_pats,
                strict_quality=True,
            )
            if m:
                strict_hits.append((a, m, False))
        if strict_hits or not allow_graceful_b_fallback:
            return strict_hits
        # Graceful fallback to B-tier ONLY when zero accounts satisfy target_min_tier (still strictly excludes BLOCK!)
        fb_hits: list[tuple[dict[str, Any], str, bool]] = []
        for a in accs_iter:
            m = _pick_live_model_for_account(
                a,
                agent_only=agent_only,
                rotate=True,
                now_ts=now_ts,
                min_tier="B",
                blocked_patterns=blocked_pats,
                strict_quality=True,
            )
            if m:
                fb_hits.append((a, m, False))
        return fb_hits

    if req.startswith("account:"):
        target_aid = req.split(":", 1)[1].strip()
        for a in all_accs:
            if a["id"] == target_aid:
                free_matched.append((a, a["defaultModel"], _is_paid_only_provider(a["providerId"])))
        return free_matched

    if req.startswith("provider:"):
        target_pid = req.split(":", 1)[1].strip()
        for a in all_accs:
            if a["providerId"] == target_pid:
                m = _pick_live_model_for_account(a, rotate=False, now_ts=now_ts, min_tier="B", blocked_patterns=blocked_pats, strict_quality=False) or a["defaultModel"]
                free_matched.append((a, m, _is_paid_only_provider(a["providerId"])))
    elif req in ("auto:free", "auto", "free"):
        # STRICTLY pure free + respects configured minModelQualityTier (never routes to paid-only or BLOCK models)
        elig = [a for a in all_accs if (a.get("inPool") or account_ids) and not _is_paid_only_provider(a["providerId"])]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=min_q_tier, allow_graceful_b_fallback=True))
    elif req == "auto:strong":
        # Strictly S/A flagship models only — never drops down to B/C/BLOCK
        elig = [a for a in all_accs if (a.get("inPool") or account_ids) and not _is_paid_only_provider(a["providerId"])]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=strong_min_tier, allow_graceful_b_fallback=False))
    elif req == "auto:daily-free":
        # STRICTLY daily_reset free channels only + quality gated
        elig = [
            a for a in all_accs
            if (a.get("inPool") or account_ids)
            and not _is_paid_only_provider(a["providerId"])
            and pool_store.get_quota_reset_tier(a["providerId"]) == "daily_reset"
        ]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=min_q_tier, allow_graceful_b_fallback=True))
    elif req in ("auto:agent", "auto:agent-smart"):
        # Strong tool-calling + large-context S/A free pool; excludes 7B–9B/weak/BLOCK models
        elig = [
            a for a in all_accs
            if (a.get("inPool") or account_ids)
            and not _is_paid_only_provider(a["providerId"])
            and _is_agent_capable_account(a)
        ]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=strong_min_tier, agent_only=True, allow_graceful_b_fallback=False))
        # Graceful fallback ONLY if user has zero strong agent channels enabled
        if not free_matched:
            elig_all = [a for a in all_accs if (a.get("inPool") or account_ids) and not _is_paid_only_provider(a["providerId"])]
            free_matched.extend(_collect_auto_free(elig_all, target_min_tier="A", allow_graceful_b_fallback=True))
        if req == "auto:agent-smart":
            budget = pool_store.get_budget_status()
            if budget["withinGuard"] and budget["paidFallbackEnabled"]:
                for a in all_accs:
                    bal = a.get("balanceInfo") or {}
                    bmeta = pool_store.get_provider_billing(a["providerId"])
                    if not bmeta.get("supportsPaidFallback"):
                        continue
                    if not (bool(a.get("paidFallbackAllowed")) or bool(bal.get("hasPaidBalance"))):
                        continue
                    paid_model = str(a.get("paidModel") or bmeta.get("paidModel") or a["defaultModel"]).strip()
                    if not _is_weak_agent_model(paid_model):
                        paid_matched.append((a, paid_model, True))
                paid_matched.sort(key=lambda x: float(pool_store.get_provider_billing(x[0]["providerId"]).get("estCnyPer1MTokens") or 9.9))
    elif req in ("auto:smart", "auto:paid"):
        # Free-first (for auto:smart), then paid-fallback accounts sorted by cheapest estCnyPer1MTokens
        if req == "auto:smart":
            elig = [a for a in all_accs if (a.get("inPool") or account_ids) and not _is_paid_only_provider(a["providerId"])]
            free_matched.extend(_collect_auto_free(elig, target_min_tier=min_q_tier, allow_graceful_b_fallback=True))
        budget = pool_store.get_budget_status()
        allow_paid = budget["withinGuard"] and (req == "auto:paid" or budget["paidFallbackEnabled"])
        if allow_paid:
            for a in all_accs:
                bal = a.get("balanceInfo") or {}
                bmeta = pool_store.get_provider_billing(a["providerId"])
                if not bmeta.get("supportsPaidFallback"):
                    continue
                eligible = bool(a.get("paidFallbackAllowed")) or bool(bal.get("hasPaidBalance"))
                if not eligible:
                    continue
                paid_model = str(a.get("paidModel") or bmeta.get("paidModel") or a["defaultModel"]).strip()
                paid_matched.append((a, paid_model, True))
            paid_matched.sort(key=lambda x: float(pool_store.get_provider_billing(x[0]["providerId"]).get("estCnyPer1MTokens") or 9.9))
    elif req == "auto:cn-free":
        elig = [a for a in all_accs if (a.get("inPool") or account_ids) and a.get("cnDirect") and not _is_paid_only_provider(a["providerId"])]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=min_q_tier, allow_graceful_b_fallback=True))
    elif req == "auto:global-free":
        elig = [a for a in all_accs if (a.get("inPool") or account_ids) and not a.get("cnDirect") and not _is_paid_only_provider(a["providerId"])]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=min_q_tier, allow_graceful_b_fallback=True))
    elif req == "auto:coding-free":
        elig = [a for a in all_accs if (a.get("inPool") or account_ids) and "coding" in (a.get("capabilities") or []) and not _is_paid_only_provider(a["providerId"])]
        free_matched.extend(_collect_auto_free(elig, target_min_tier=strong_min_tier, allow_graceful_b_fallback=True))
    elif req == "auto:vision-free":
        for a in all_accs:
            if (a.get("inPool") or account_ids) and "vision" in (a.get("capabilities") or []) and not _is_paid_only_provider(a["providerId"]):
                free_matched.append((a, a["defaultModel"], False))
    else:
        # Try explicit "providerId::model" syntax
        if "::" in req:
            pid, mid = req.split("::", 1)
            for a in all_accs:
                if a["providerId"] == pid.strip():
                    free_matched.append((a, mid.strip() or a["defaultModel"], _is_paid_only_provider(a["providerId"])))
        else:
            for a in all_accs:
                if req == a.get("defaultModel") or req in (a.get("models") or []):
                    free_matched.append((a, req, _is_paid_only_provider(a["providerId"])))
            if not free_matched and ":free" in req.lower():
                for a in all_accs:
                    if a["providerId"] == "openrouter":
                        free_matched.append((a, req, False))
            if not free_matched:
                for a in all_accs:
                    if (a.get("isActivePrimary") or a.get("inPool")) and not _is_paid_only_provider(a["providerId"]):
                        free_matched.append((a, req, False))

    def _is_account_ready(a: dict[str, Any]) -> bool:
        if float(a.get("cooldownUntil") or 0) > now_ts:
            return False
        if int(a.get("usedToday") or 0) >= int(a.get("dailyLimit") or 1):
            return False
        if a.get("rateLimitRemainingReq") == 0 and float(a.get("rateLimitResetAt") or 0) > now_ts:
            return False
        return True

    def _order_tier(tier_items: list[tuple[dict[str, Any], str, bool]]) -> list[tuple[dict[str, Any], str, bool]]:
        global _RR_COUNTER
        if not tier_items:
            return []
        ready = [x for x in tier_items if _is_account_ready(x[0])]
        cooling = [x for x in tier_items if x not in ready]

        def _eff_latency(a: dict[str, Any]) -> int:
            return int(a.get("ewmaLatencyMs") or a.get("lastLatencyMs") or 5000)

        def _is_oversized(a: dict[str, Any]) -> int:
            if estimated_tokens <= 0:
                return 0
            lim = PROVIDER_SAFE_INPUT_TOKENS.get(str(a.get("providerId") or ""), 120000)
            return 1 if estimated_tokens > lim else 0

        _tier_order = {"daily_reset": 0, "expiring_grant": 1, "permanent_free": 2, "paid": 3}

        def _quota_rank(a: dict[str, Any]) -> int:
            return _tier_order.get(pool_store.get_quota_reset_tier(a.get("providerId") or ""), 1)

        def _load_tuple(a: dict[str, Any]) -> tuple[int, int]:
            ld = scheduler.SCHEDULER.get_channel_load(a)
            return (1 if ld["congested"] else 0, int(ld["inFlight"]))

        def sort_key(triple: tuple[dict[str, Any], str, bool]):
            a = triple[0]
            m_sel = triple[1]
            st = a.get("lastStatus")
            # Treat expired cooldown (already filtered into `ready`) as rank 1 so recovered channels rejoin smoothly
            healthy_rank = 0 if st == "healthy" else (1 if st in ("untested", "cooldown") else 2)
            fail_pen = min(5, int(a.get("consecutiveFailures") or 0))
            lat = _eff_latency(a)
            slow_tier = 1 if (healthy_rank == 0 and lat > 15000) else 0
            oversize_pen = _is_oversized(a)
            congested, inf = _load_tuple(a)
            q_info = model_quality.classify_model(m_sel, provider_id=a.get("providerId") or "", blocked_patterns=blocked_pats)
            q_pen = 4 - int(q_info.get("rank") or 2)  # S=0, A=1, B=2
            if strategy == "daily_quota_first":
                return (oversize_pen, healthy_rank, slow_tier, congested, _quota_rank(a), inf, fail_pen, q_pen, lat, int(a.get("usedToday") or 0))
            if strategy == "lowest_latency":
                return (oversize_pen, healthy_rank, congested, inf, fail_pen, lat, q_pen, -int(a.get("priority") or 50))
            if strategy == "least_used":
                ratio = float(a.get("usedToday") or 0) / max(1, int(a.get("dailyLimit") or 1))
                return (oversize_pen, healthy_rank, slow_tier, congested, inf, fail_pen, ratio, q_pen, -int(a.get("priority") or 50))
            if strategy == "cn_first":
                return (oversize_pen, 0 if a.get("cnDirect") else 1, healthy_rank, slow_tier, congested, inf, fail_pen, q_pen, lat, -int(a.get("priority") or 50))
            return (oversize_pen, healthy_rank, slow_tier, congested, inf, fail_pen, q_pen, -int(a.get("priority") or 50), lat, int(a.get("usedToday") or 0))

        ready.sort(key=sort_key)
        if strategy in ("priority_round_robin", "daily_quota_first") and len(ready) > 1:
            with _RR_LOCK:
                shift = _RR_COUNTER % len(ready)
                _RR_COUNTER += 1
            if strategy == "daily_quota_first":
                # Rotate only idle, uncongested channels inside each quota tier so bursts fan out to idle channels first
                daily_fast = [x for x in ready if _is_oversized(x[0]) == 0 and _load_tuple(x[0]) == (0, 0) and x[0].get("lastStatus") == "healthy" and _eff_latency(x[0]) <= 15000 and _quota_rank(x[0]) == 0 and int(x[0].get("consecutiveFailures") or 0) == 0]
                grant_fast = [x for x in ready if _is_oversized(x[0]) == 0 and _load_tuple(x[0]) == (0, 0) and x[0].get("lastStatus") == "healthy" and _eff_latency(x[0]) <= 15000 and _quota_rank(x[0]) == 1 and int(x[0].get("consecutiveFailures") or 0) == 0]
                rest = [x for x in ready if x not in daily_fast and x not in grant_fast]
                if len(daily_fast) > 1:
                    s = shift % len(daily_fast)
                    daily_fast = daily_fast[s:] + daily_fast[:s]
                if len(grant_fast) > 1:
                    s = shift % len(grant_fast)
                    grant_fast = grant_fast[s:] + grant_fast[:s]
                ready = daily_fast + grant_fast + rest
            else:
                fast_good = [x for x in ready if _is_oversized(x[0]) == 0 and _load_tuple(x[0]) == (0, 0) and x[0].get("lastStatus") == "healthy" and _eff_latency(x[0]) <= 15000 and int(x[0].get("consecutiveFailures") or 0) == 0]
                rest_good = [x for x in ready if x not in fast_good and x[0].get("lastStatus") != "error"]
                bad = [x for x in ready if x[0].get("lastStatus") == "error"]
                if len(fast_good) > 1:
                    s = shift % len(fast_good)
                    fast_good = fast_good[s:] + fast_good[:s]
                elif len(rest_good) > 1:
                    s = shift % len(rest_good)
                    rest_good = rest_good[s:] + rest_good[:s]
                ready = fast_good + rest_good + bad
        return ready + cooling

    # Free ready ALWAYS precedes paid fallback; paid fallback precedes cooling free accounts in auto:smart / auto:agent-smart!
    if req in ("auto:smart", "auto:agent-smart") and paid_matched:
        free_ready = [x for x in free_matched if _is_account_ready(x[0])]
        free_cool = [x for x in free_matched if x not in free_ready]
        return _order_tier(free_ready) + _order_tier(paid_matched) + _order_tier(free_cool)

    return _order_tier(free_matched) + _order_tier(paid_matched)


def list_gateway_models() -> dict[str, Any]:
    """Return OpenAI /v1/models compatible payload covering virtual routes + all live pool models."""
    now_ts = int(time.time())
    data: list[dict[str, Any]] = []
    seen: set[str] = set()
    for vm in VIRTUAL_MODELS:
        seen.add(vm["id"])
        data.append({"id": vm["id"], "object": "model", "created": now_ts, "owned_by": vm["owned_by"], "description": vm["label"]})

    pool = pool_store.load_pool_raw()
    for a in pool["accounts"]:
        if not a.get("enabled"):
            continue
        acc_route = f"account:{a['id']}"
        if acc_route not in seen:
            seen.add(acc_route)
            data.append({"id": acc_route, "object": "model", "created": now_ts, "owned_by": a["providerId"], "description": f"{a['alias']} ({a['defaultModel']})"})
        for m in a.get("models") or []:
            if m not in seen:
                seen.add(m)
                data.append({"id": m, "object": "model", "created": now_ts, "owned_by": a["providerId"]})
            scoped = f"{a['providerId']}::{m}"
            if scoped not in seen:
                seen.add(scoped)
                data.append({"id": scoped, "object": "model", "created": now_ts, "owned_by": a["providerId"]})
    return {"object": "list", "data": data}


def _sync_scheduler_config(settings: dict[str, Any]) -> None:
    scheduler.SCHEDULER.configure(
        max_global_in_flight=int(settings.get("maxGlobalInFlight") or 16),
        max_batch_in_flight=int(settings.get("maxBatchInFlight") or 4),
        max_queue_depth=int(settings.get("maxQueueDepth") or 64),
        max_concurrent_batch_jobs=int(settings.get("maxConcurrentBatchJobs") or 2),
    )


def _iter_leased_candidates(
    selected: list[tuple[dict[str, Any], str, bool]],
    *,
    wait_timeout: float = 3.0,
):
    """Yield `(attempt_idx, acc, upstream_model, is_paid_fallback)` with an active channel lease.
    Prefers immediately available channels (below concurrency & local RPM cap) and only waits
    when every candidate in `selected` is temporarily saturated.
    Caller MUST call `scheduler.SCHEDULER.release_channel(acc['id'])` in a `finally:` block.
    """
    deferred: list[tuple[dict[str, Any], str, bool]] = []
    attempt = 0
    for acc, upstream_model, is_paid in selected:
        ok_ch, _ = scheduler.SCHEDULER.try_acquire_channel(acc)
        if not ok_ch:
            deferred.append((acc, upstream_model, is_paid))
            continue
        attempt += 1
        yield attempt, acc, upstream_model, is_paid

    remaining = list(deferred)
    while remaining:
        waited = scheduler.SCHEDULER.wait_for_any_channel(remaining, timeout=wait_timeout)
        if waited is not None:
            r_idx, acc, upstream_model, is_paid = waited
            remaining.pop(r_idx)
            attempt += 1
            yield attempt, acc, upstream_model, is_paid
            continue
        remaining.sort(key=lambda item: scheduler.SCHEDULER.get_channel_load(item[0])["inFlight"])
        acc, upstream_model, is_paid = remaining.pop(0)
        scheduler.SCHEDULER.try_acquire_channel(acc, force=True)
        attempt += 1
        yield attempt, acc, upstream_model, is_paid


def route_chat_completion(
    payload: dict[str, Any],
    *,
    account_ids: list[str] | None = None,
    source_tag: str = "gateway",
    priority: str | None = None,
    client_name: str = "",
) -> tuple[int, dict[str, Any]]:
    """Execute an OpenAI-compatible chat completion with priority scheduling, RPM protection, and multi-key failover."""
    settings = pool_store.load_settings()
    if source_tag == "gateway" and not settings.get("gatewayEnabled", True):
        return 503, {"error": {"message": "本地算力泉免费网关已暂停，请在算力泉页面开启", "type": "gateway_disabled"}}

    requested_model = str(payload.get("model") or "auto:free").strip()
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        return 400, {"error": {"message": "messages 不能为空", "type": "invalid_request_error"}}

    _sync_scheduler_config(settings)
    prio_int, prio_name = scheduler.infer_request_priority(
        header_priority=priority,
        requested_model=requested_model,
        source_tag=source_tag,
    )
    with scheduler.SCHEDULER.request_slot(prio_int) as slot:
        if not slot.acquired:
            return 429, {
                "error": {
                    "message": slot.reason,
                    "type": "gateway_congested",
                    "retryAfterSec": slot.retry_after_sec,
                    "priority": prio_name,
                }
            }
        return _route_chat_completion_admitted(
            payload,
            settings=settings,
            requested_model=requested_model,
            messages=messages,
            account_ids=account_ids,
            source_tag=source_tag,
            priority_name=prio_name,
            queue_wait_ms=slot.wait_ms,
            client_name=client_name,
        )


_DAILY_LIMIT_429_RE = re.compile(
    r"(daily|today|day\s+limit|quota|exhaust|exceeded|上限|超出|当日|今日)",
    re.IGNORECASE,
)

_ACCOUNT_WIDE_429_RE = re.compile(
    r"(insufficient[\s_]+balance|余额不足|account[\s_-]*(quota|daily|limit)|账号.*上限)",
    re.IGNORECASE,
)


def _isolate_per_model_429(acc: dict[str, Any], upstream_model: str, err_txt: str, upstream_ra: int) -> bool:
    """Cool down only the rate-limited model on providers whose 429 limits are per-model.
    Returns True when the account still has sibling models ready so whole-account cooldown can be skipped.
    """
    pid = str(acc.get("providerId") or "")
    if pid == "ovhcloud-ai-endpoints":
        # OVHcloud enforces 2 RPM per model: cool ONLY this model so the other models stay usable.
        pool_store.mark_account_model_cooldown(acc["id"], upstream_model, upstream_ra or 65, promote_next=False)
        return True
    if pid == "modelscope":
        # Account-wide exhaustion (e.g. HTTP 429 "insufficient balance") affects all sibling models:
        # fail fast into whole-account cooldown instead of churning through every sibling model.
        if _ACCOUNT_WIDE_429_RE.search(err_txt or ""):
            return False
        # ModelScope per-model RPM / per-model daily limits: isolate only the limited model.
        is_daily = bool(_DAILY_LIMIT_429_RE.search(err_txt or ""))
        cd_model = upstream_ra if upstream_ra > 0 else (6 * 3600 if is_daily else 90)
        pool_store.mark_account_model_cooldown(acc["id"], upstream_model, cd_model, promote_next=is_daily)
        siblings = [m for m in pool_store.get_available_models(acc) if m != upstream_model]
        return bool(siblings)
    return False


def _route_chat_completion_admitted(
    payload: dict[str, Any],
    *,
    settings: dict[str, Any],
    requested_model: str,
    messages: list[dict[str, Any]],
    account_ids: list[str] | None,
    source_tag: str,
    priority_name: str,
    queue_wait_ms: int,
    client_name: str = "",
) -> tuple[int, dict[str, Any]]:

    extra_params = _extract_extra_chat_params(payload)
    est_tokens = _estimate_request_tokens(messages, extra_params)
    candidates = _select_candidates(
        requested_model,
        account_ids=account_ids,
        strategy=str(settings.get("strategy") or "priority_round_robin"),
        estimated_tokens=est_tokens,
    )
    if not candidates:
        return 503, {
            "error": {
                "message": f"号池中没有匹配「{requested_model}」的已启用账号，请先在号池中启用或添加免费 API Key",
                "type": "no_available_channel",
            }
        }

    # If a caller uses explicit `provider::model` on a free provider, optionally append 1 sibling model + auto:free rescue on 402/404/410
    if "::" in requested_model and not account_ids and settings.get("fallbackOnExplicitModelError", True):
        prim_acc, prim_mod, prim_paid = candidates[0]
        if not prim_paid:
            seen_pairs = {(c[0]["id"], c[1]) for c in candidates}
            for alt_m in pool_store.get_available_models(prim_acc):
                if alt_m != prim_mod and (prim_acc["id"], alt_m) not in seen_pairs:
                    candidates.append((prim_acc, alt_m, False))
                    seen_pairs.add((prim_acc["id"], alt_m))
                    break
            for fb in _select_candidates("auto:free", strategy=str(settings.get("strategy") or "priority_round_robin"), estimated_tokens=est_tokens)[:2]:
                if (fb[0]["id"], fb[1]) not in seen_pairs:
                    candidates.append(fb)
                    seen_pairs.add((fb[0]["id"], fb[1]))

    max_retries = min(len(candidates), int(settings.get("maxRetries") or 4))
    timeout_sec = int(settings.get("requestTimeoutSec") or 45)
    cd_429 = int(settings.get("cooldownSeconds429") or 90)
    cd_err = int(settings.get("cooldownSecondsError") or 45)

    temperature = payload.get("temperature")
    max_tokens = payload.get("max_tokens")
    top_p = payload.get("top_p")
    resolved_model = resolve_model_alias(requested_model)
    is_auto_route = resolved_model.startswith("auto:") or resolved_model in ("auto", "free")

    trail: list[dict[str, Any]] = []
    last_err = "所有候选通道均调用失败"
    last_status = 502

    selected = candidates[:max_retries]
    short_non_stream = isinstance(max_tokens, int) and 0 < max_tokens <= 512
    for idx, acc, upstream_model, is_paid_fallback in _iter_leased_candidates(selected):
        try:
            if is_paid_fallback and not pool_store.get_budget_status()["withinGuard"]:
                last_err = "已触发今日付费兜底限额保护（请调高上限或切回 auto:free）"
                last_status = 429
                continue
            # Only tighten early-attempt timeout for short replies; long non-streaming generations legitimately take 25-45s
            attempt_timeout = min(timeout_sec, 22) if (is_auto_route and short_non_stream and idx < len(selected)) else timeout_sec
            ok, status_code, resp_json, err_txt, latency_ms, rl_meta = _call_upstream_chat_with_meta(
                acc,
                upstream_model,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                top_p=top_p,
                extra_params=extra_params,
                timeout=attempt_timeout,
            )
        finally:
            scheduler.SCHEDULER.release_channel(acc["id"])
        if ok:
            reply_txt, pt, ct, tt = _extract_reply_and_tokens(resp_json)
            est_cost_cny = 0.0
            if is_paid_fallback:
                rate = float(pool_store.get_provider_billing(acc["providerId"]).get("estCnyPer1MTokens") or 2.0)
                est_cost_cny = pool_store.record_paid_spend(tt or 300, rate)
            pool_store.record_account_call_outcome(
                acc["id"],
                ok=True,
                status_code=status_code,
                latency_ms=latency_ms,
                tokens=tt,
                rate_limit_remaining=rl_meta.get("remainingRequests"),
                rate_limit_reset_at=rl_meta.get("resetAt"),
            )
            trail.append(
                {
                    "attempt": idx,
                    "accountId": acc["id"],
                    "alias": acc["alias"],
                    "providerId": acc["providerId"],
                    "model": upstream_model,
                    "billingTier": "paid_fallback" if is_paid_fallback else "free",
                    "status": status_code,
                    "latencyMs": latency_ms,
                    "ok": True,
                }
            )
            pool_store.append_request_log(
                {
                    "id": f"req_{uuid.uuid4().hex[:10]}",
                    "ts": pool_store.iso_now(),
                    "source": source_tag,
                    "client": client_name,
                    "requestedModel": requested_model,
                    "routedAccountId": acc["id"],
                    "routedAlias": acc["alias"],
                    "providerId": acc["providerId"],
                    "actualModel": upstream_model,
                    "billingTier": "paid_fallback" if is_paid_fallback else "free",
                    "estCostCny": est_cost_cny,
                    "ok": True,
                    "status": status_code,
                    "latencyMs": latency_ms,
                    "promptTokens": pt,
                    "completionTokens": ct,
                    "totalTokens": tt,
                    "attempts": idx,
                    "failoverCount": idx - 1,
                    "error": "",
                    "preview": reply_txt[:90],
                }
            )
            out = dict(resp_json)
            meta_obj = {
                "requestedModel": requested_model,
                "routedAccountId": acc["id"],
                "routedAlias": acc["alias"],
                "providerId": acc["providerId"],
                "actualModel": upstream_model,
                "billingTier": "paid_fallback" if is_paid_fallback else "free",
                "estCostCny": est_cost_cny,
                "latencyMs": latency_ms,
                "priority": priority_name,
                "queueWaitMs": queue_wait_ms,
                "attempts": idx,
                "failoverTrail": trail,
            }
            out["x_tokenspring"] = meta_obj
            out["x_cockpit"] = meta_obj
            return 200, out

        # Failure path: per-model 402/429 isolation, honor upstream Retry-After, trigger async heal, and failover
        is_per_model_prov = acc["providerId"] in pool_store.PER_MODEL_QUOTA_PROVIDERS
        is_rate_limit = status_code == 429 or "rate limit" in err_txt.lower() or "quota" in err_txt.lower()
        upstream_ra = int(rl_meta.get("retryAfterSec") or 0)
        isolated_402 = False
        isolated_429 = False
        if status_code == 402 and is_per_model_prov:
            pool_store.mark_account_model_cooldown(acc["id"], upstream_model, 24 * 3600, promote_next=True)
            _trigger_async_model_heal(acc["id"], failed_model=upstream_model, failed_status=402)
            # Keep account ready for its sibling free models; only cool down if zero models left
            isolated_402 = any(m != upstream_model for m in pool_store.get_available_models(acc))
            cd_sec = 0 if isolated_402 else cd_429
        elif status_code == 429 and _isolate_per_model_429(acc, upstream_model, err_txt, upstream_ra):
            isolated_429 = True
            cd_sec = 0
        elif is_rate_limit:
            cd_sec = upstream_ra if upstream_ra > 0 else cd_429
        elif status_code in (0, 408, 500, 502, 503, 504):
            cd_sec = cd_err
        else:
            cd_sec = 0
        if status_code in (400, 404, 410) and upstream_model == acc.get("defaultModel"):
            _trigger_async_model_heal(acc["id"], failed_model=upstream_model, failed_status=status_code)
        # Skip tainting whole account health when a single per-model 402/429 was cleanly isolated to that model
        if not (isolated_402 or isolated_429):
            pool_store.record_account_call_outcome(
                acc["id"],
                ok=False,
                status_code=status_code,
                latency_ms=latency_ms,
                error=err_txt,
                cooldown_sec=cd_sec,
                rate_limit_remaining=rl_meta.get("remainingRequests"),
                rate_limit_reset_at=rl_meta.get("resetAt"),
            )
        trail.append(
            {
                "attempt": idx,
                "accountId": acc["id"],
                "alias": acc["alias"],
                "providerId": acc["providerId"],
                "model": upstream_model,
                "status": status_code,
                "latencyMs": latency_ms,
                "ok": False,
                "error": err_txt[:140],
            }
        )
        last_err = f"{acc['alias']} ({upstream_model}): {err_txt}"
        last_status = status_code if status_code in (400, 401, 403, 429) else 502

    pool_store.append_request_log(
        {
            "id": f"req_{uuid.uuid4().hex[:10]}",
            "ts": pool_store.iso_now(),
            "source": source_tag,
            "client": client_name,
            "requestedModel": requested_model,
            "routedAccountId": trail[-1]["accountId"] if trail else "",
            "routedAlias": trail[-1]["alias"] if trail else "",
            "providerId": trail[-1]["providerId"] if trail else "",
            "actualModel": trail[-1]["model"] if trail else "",
            "ok": False,
            "status": last_status,
            "latencyMs": sum(int(t.get("latencyMs") or 0) for t in trail),
            "promptTokens": 0,
            "completionTokens": 0,
            "totalTokens": 0,
            "attempts": len(trail),
            "failoverCount": max(0, len(trail) - 1),
            "error": last_err[:200],
            "preview": "",
        }
    )
    return last_status, {
        "error": {
            "message": f"经 {len(trail)} 次切号重试仍失败：{last_err}",
            "type": "upstream_failover_exhausted",
            "failoverTrail": trail,
        }
    }


def _emit_json_as_sse(resp_json: dict[str, Any], write_chunk_cb: Callable[[bytes], None]) -> None:
    """Fallback adapter when an upstream ignores stream=true and replies with a single JSON completion."""
    cid = str(resp_json.get("id") or f"chatcmpl-{uuid.uuid4().hex[:12]}")
    created = int(resp_json.get("created") or time.time())
    model = str(resp_json.get("model") or "auto:free")
    choices = resp_json.get("choices") or []
    msg = (choices[0].get("message") or {}) if (choices and isinstance(choices[0], dict)) else {}
    content = str(msg.get("content") or msg.get("reasoning_content") or msg.get("reasoning") or "")
    tool_calls = msg.get("tool_calls") or []
    finish_reason = str((choices[0].get("finish_reason") if (choices and isinstance(choices[0], dict)) else None) or ("tool_calls" if tool_calls else "stop"))

    c0 = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
    write_chunk_cb(f"data: {json.dumps(c0, ensure_ascii=False)}\n\n".encode("utf-8"))
    if content:
        for i in range(0, len(content), 80):
            c = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"content": content[i : i + 80]}, "finish_reason": None}]}
            write_chunk_cb(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
    if tool_calls:
        tc_deltas = []
        for idx, tc in enumerate(tool_calls):
            if isinstance(tc, dict):
                tc_deltas.append({"index": idx, "id": tc.get("id"), "type": tc.get("type", "function"), "function": tc.get("function")})
        if tc_deltas:
            ct = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"tool_calls": tc_deltas}, "finish_reason": None}]}
            write_chunk_cb(f"data: {json.dumps(ct, ensure_ascii=False)}\n\n".encode("utf-8"))
    c_end = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}], "usage": resp_json.get("usage")}
    write_chunk_cb(f"data: {json.dumps(c_end, ensure_ascii=False)}\n\n".encode("utf-8"))
    write_chunk_cb(b"data: [DONE]\n\n")


def route_chat_completion_stream(
    payload: dict[str, Any],
    write_headers_cb: Callable[[int, str], None],
    write_chunk_cb: Callable[[bytes], None],
    *,
    account_ids: list[str] | None = None,
    source_tag: str = "gateway",
    priority: str | None = None,
    client_name: str = "",
) -> tuple[bool, int, dict[str, Any]]:
    """True SSE streaming proxy with priority admission, per-channel concurrency/RPM control, and pre-first-byte failover."""
    settings = pool_store.load_settings()
    if source_tag in ("gateway", "anthropic") and not settings.get("gatewayEnabled", True):
        return False, 503, {"error": {"message": "本地算力泉免费网关已暂停，请在算力泉页面开启", "type": "gateway_disabled"}}

    requested_model = str(payload.get("model") or "auto:free").strip()
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        return False, 400, {"error": {"message": "messages 不能为空", "type": "invalid_request_error"}}

    _sync_scheduler_config(settings)
    prio_int, prio_name = scheduler.infer_request_priority(
        header_priority=priority,
        requested_model=requested_model,
        source_tag=source_tag,
    )
    with scheduler.SCHEDULER.request_slot(prio_int) as slot:
        if not slot.acquired:
            return False, 429, {
                "error": {
                    "message": slot.reason,
                    "type": "gateway_congested",
                    "retryAfterSec": slot.retry_after_sec,
                    "priority": prio_name,
                }
            }
        return _route_chat_completion_stream_admitted(
            payload,
            write_headers_cb,
            write_chunk_cb,
            settings=settings,
            requested_model=requested_model,
            messages=messages,
            account_ids=account_ids,
            source_tag=source_tag,
            priority_name=prio_name,
            queue_wait_ms=slot.wait_ms,
            client_name=client_name,
        )


def _route_chat_completion_stream_admitted(
    payload: dict[str, Any],
    write_headers_cb: Callable[[int, str], None],
    write_chunk_cb: Callable[[bytes], None],
    *,
    settings: dict[str, Any],
    requested_model: str,
    messages: list[dict[str, Any]],
    account_ids: list[str] | None,
    source_tag: str,
    priority_name: str,
    queue_wait_ms: int,
    client_name: str = "",
) -> tuple[bool, int, dict[str, Any]]:

    extra_params = _extract_extra_chat_params(payload)
    est_tokens = _estimate_request_tokens(messages, extra_params)
    candidates = _select_candidates(
        requested_model,
        account_ids=account_ids,
        strategy=str(settings.get("strategy") or "priority_round_robin"),
        estimated_tokens=est_tokens,
    )
    if not candidates:
        return False, 503, {
            "error": {
                "message": f"号池中没有匹配「{requested_model}」的已启用账号，请先在号池中启用或添加免费 API Key",
                "type": "no_available_channel",
            }
        }

    if "::" in requested_model and not account_ids and settings.get("fallbackOnExplicitModelError", True):
        prim_acc, prim_mod, prim_paid = candidates[0]
        if not prim_paid:
            seen_pairs = {(c[0]["id"], c[1]) for c in candidates}
            for alt_m in pool_store.get_available_models(prim_acc):
                if alt_m != prim_mod and (prim_acc["id"], alt_m) not in seen_pairs:
                    candidates.append((prim_acc, alt_m, False))
                    seen_pairs.add((prim_acc["id"], alt_m))
                    break
            for fb in _select_candidates("auto:free", strategy=str(settings.get("strategy") or "priority_round_robin"), estimated_tokens=est_tokens)[:2]:
                if (fb[0]["id"], fb[1]) not in seen_pairs:
                    candidates.append(fb)
                    seen_pairs.add((fb[0]["id"], fb[1]))

    max_retries = min(len(candidates), int(settings.get("maxRetries") or 4))
    timeout_sec = int(settings.get("requestTimeoutSec") or 45)
    cd_429 = int(settings.get("cooldownSeconds429") or 90)
    cd_err = int(settings.get("cooldownSecondsError") or 45)
    temperature = payload.get("temperature")
    max_tokens = payload.get("max_tokens")
    top_p = payload.get("top_p")
    resolved_model = resolve_model_alias(requested_model)
    is_auto_route = resolved_model.startswith("auto:") or resolved_model in ("auto", "free")

    trail: list[dict[str, Any]] = []
    last_err = "所有候选通道均调用失败"
    last_status = 502
    selected = candidates[:max_retries]

    for idx, acc, upstream_model, is_paid_fallback in _iter_leased_candidates(selected):
        if is_paid_fallback and not pool_store.get_budget_status()["withinGuard"]:
            scheduler.SCHEDULER.release_channel(acc["id"])
            last_err = "已触发今日付费兜底限额保护（请调高上限或切回 auto:free）"
            last_status = 429
            continue

        url, req = _build_upstream_request(
            acc,
            upstream_model,
            messages,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            extra_params=extra_params,
        )
        opener = _opener_for_url(url)
        attempt_timeout = min(timeout_sec, 25) if (is_auto_route and idx < len(selected)) else timeout_sec
        t0 = time.time()
        headers_sent = False
        rl_meta: dict[str, Any] = {}
        try:
            with opener.open(req, timeout=attempt_timeout) as resp:
                status_code = int(resp.status)
                rl_meta = _parse_rate_limit_headers(dict(resp.headers.items()))
                ctype = str(resp.headers.get("Content-Type") or "").lower()

                route_hdrs = {
                    "X-TokenSpring-Provider": str(acc["providerId"]),
                    "X-TokenSpring-Model": str(upstream_model),
                    "X-TokenSpring-Account": str(acc["id"]),
                    "X-TokenSpring-Billing": "paid_fallback" if is_paid_fallback else "free",
                    "X-TokenSpring-Priority": priority_name,
                    "X-TokenSpring-Queue-Wait-Ms": str(queue_wait_ms),
                }

                def _emit_headers(st_code: int, ctype_val: str) -> None:
                    try:
                        write_headers_cb(st_code, ctype_val, route_hdrs)  # type: ignore[call-arg]
                    except TypeError:
                        write_headers_cb(st_code, ctype_val)

                if "text/event-stream" not in ctype:
                    raw = resp.read().decode("utf-8", errors="replace")
                    latency_ms = int((time.time() - t0) * 1000)
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and parsed.get("error"):
                        err_obj = parsed["error"]
                        msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                        raise RuntimeError(f"HTTP {status_code}: {str(msg)[:240]}")
                    _emit_headers(200, "text/event-stream; charset=utf-8")
                    headers_sent = True
                    _emit_json_as_sse(parsed, write_chunk_cb)
                    reply_txt, pt, ct, tt = _extract_reply_and_tokens(parsed)
                    ttft_ms = latency_ms
                else:
                    _emit_headers(200, "text/event-stream; charset=utf-8")
                    headers_sent = True
                    preview_parts: list[str] = []
                    pt = ct = tt = 0
                    ttft_ms = 0
                    saw_done = False

                    while True:
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        if ttft_ms == 0 and raw_line.strip():
                            ttft_ms = int((time.time() - t0) * 1000)
                        write_chunk_cb(raw_line)

                        line_s = raw_line.decode("utf-8", errors="replace").strip()
                        if line_s.startswith("data:"):
                            ds = line_s[5:].strip()
                            if ds == "[DONE]":
                                saw_done = True
                            else:
                                try:
                                    obj = json.loads(ds)
                                    u = obj.get("usage")
                                    if isinstance(u, dict):
                                        pt = int(u.get("prompt_tokens") or pt)
                                        ct = int(u.get("completion_tokens") or ct)
                                        tt = int(u.get("total_tokens") or (pt + ct) or tt)
                                    chs = obj.get("choices") or []
                                    if chs and isinstance(chs[0], dict):
                                        d = chs[0].get("delta") or {}
                                        piece = d.get("content") or d.get("reasoning_content") or d.get("reasoning") or ""
                                        if piece and len("".join(preview_parts)) < 120:
                                            preview_parts.append(str(piece))
                                except Exception:
                                    pass
                    if not saw_done:
                        write_chunk_cb(b"\ndata: [DONE]\n\n")
                    latency_ms = int((time.time() - t0) * 1000)
                    reply_txt = "".join(preview_parts).strip()

                est_cost_cny = 0.0
                if is_paid_fallback:
                    rate = float(pool_store.get_provider_billing(acc["providerId"]).get("estCnyPer1MTokens") or 2.0)
                    est_cost_cny = pool_store.record_paid_spend(tt or 300, rate)
                pool_store.record_account_call_outcome(
                    acc["id"],
                    ok=True,
                    status_code=status_code,
                    latency_ms=ttft_ms or latency_ms,
                    tokens=tt,
                    rate_limit_remaining=rl_meta.get("remainingRequests"),
                    rate_limit_reset_at=rl_meta.get("resetAt"),
                )
                pool_store.append_request_log(
                    {
                        "id": f"req_{uuid.uuid4().hex[:10]}",
                        "ts": pool_store.iso_now(),
                        "source": f"{source_tag}:stream",
                        "client": client_name,
                        "requestedModel": requested_model,
                        "routedAccountId": acc["id"],
                        "routedAlias": acc["alias"],
                        "providerId": acc["providerId"],
                        "actualModel": upstream_model,
                        "billingTier": "paid_fallback" if is_paid_fallback else "free",
                        "estCostCny": est_cost_cny,
                        "ok": True,
                        "status": status_code,
                        "latencyMs": latency_ms,
                        "ttftMs": ttft_ms,
                        "promptTokens": pt,
                        "completionTokens": ct,
                        "totalTokens": tt,
                        "attempts": idx,
                        "failoverCount": idx - 1,
                        "error": "",
                        "preview": reply_txt[:90],
                    }
                )
                return True, 200, {
                    "requestedModel": requested_model,
                    "routedAccountId": acc["id"],
                    "providerId": acc["providerId"],
                    "actualModel": upstream_model,
                    "latencyMs": latency_ms,
                    "ttftMs": ttft_ms,
                }
        except urllib.error.HTTPError as he:
            latency_ms = int((time.time() - t0) * 1000)
            rl_meta = _parse_rate_limit_headers(dict(he.headers.items()) if he.headers else {})
            try:
                err_body = he.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = str(he.reason)
            status_code = int(he.code)
            err_txt = f"HTTP {status_code}: {err_body[:200]}"
        except Exception as exc:
            latency_ms = int((time.time() - t0) * 1000)
            status_code = 0
            err_txt = str(exc)[:240]
        finally:
            scheduler.SCHEDULER.release_channel(acc["id"])

        if headers_sent:
            # Already started streaming to downstream client; cannot retry cleanly
            return True, 200, {"partial": True, "error": err_txt}

        is_per_model_prov = acc["providerId"] in pool_store.PER_MODEL_QUOTA_PROVIDERS
        is_rate_limit = status_code == 429 or "rate limit" in err_txt.lower() or "quota" in err_txt.lower()
        upstream_ra = int(rl_meta.get("retryAfterSec") or 0)
        isolated_402 = False
        isolated_429 = False
        if status_code == 402 and is_per_model_prov:
            pool_store.mark_account_model_cooldown(acc["id"], upstream_model, 24 * 3600, promote_next=True)
            _trigger_async_model_heal(acc["id"], failed_model=upstream_model, failed_status=402)
            isolated_402 = any(m != upstream_model for m in pool_store.get_available_models(acc))
            cd_sec = 0 if isolated_402 else cd_429
        elif status_code == 429 and _isolate_per_model_429(acc, upstream_model, err_txt, upstream_ra):
            isolated_429 = True
            cd_sec = 0
        else:
            cd_sec = (upstream_ra if upstream_ra > 0 else cd_429) if is_rate_limit else (cd_err if status_code in (0, 408, 500, 502, 503, 504) else 0)
        if status_code in (400, 404, 410) and upstream_model == acc.get("defaultModel"):
            _trigger_async_model_heal(acc["id"], failed_model=upstream_model, failed_status=status_code)
        if not (isolated_402 or isolated_429):
            pool_store.record_account_call_outcome(
                acc["id"],
                ok=False,
                status_code=status_code,
                latency_ms=latency_ms,
                error=err_txt,
                cooldown_sec=cd_sec,
                rate_limit_remaining=rl_meta.get("remainingRequests"),
                rate_limit_reset_at=rl_meta.get("resetAt"),
            )
        trail.append({"attempt": idx, "accountId": acc["id"], "alias": acc["alias"], "providerId": acc["providerId"], "model": upstream_model, "status": status_code, "latencyMs": latency_ms, "ok": False, "error": err_txt[:140]})
        last_err = f"{acc['alias']} ({upstream_model}): {err_txt}"
        last_status = status_code if status_code in (400, 401, 403, 429) else 502

    return False, last_status, {
        "error": {
            "message": f"经 {len(trail)} 次切号重试仍失败：{last_err}",
            "type": "upstream_failover_exhausted",
            "failoverTrail": trail,
        }
    }


def probe_account(account_id: str, model_override: str | None = None) -> dict[str, Any]:
    """Minimal live token probe against one account to verify Key + Model + Latency.
    Auto-falls back across up to 2 backup models on 429/404/503 if model_override is not set.
    """
    acc = pool_store.get_account_secret(account_id)
    if not acc:
        return {"ok": False, "error": f"未找到账号：{account_id}"}
    if not acc.get("apiKey"):
        return {"ok": False, "error": "该账号未配置 API Key"}
    if model_override:
        models_to_try = [model_override.strip()]
    else:
        avail = pool_store.get_available_models(acc)
        models_to_try = avail[:4] if avail else [str(acc.get("defaultModel") or "").strip()]
        models_to_try = [m for m in models_to_try if m]

    ok = False
    status_code = 0
    resp_json: dict[str, Any] = {}
    err_txt = ""
    latency_ms = 0
    used_model = models_to_try[0]
    is_per_model_prov = acc["providerId"] in pool_store.PER_MODEL_QUOTA_PROVIDERS

    for m in models_to_try:
        used_model = m
        ok, status_code, resp_json, err_txt, latency_ms = _call_upstream_chat(
            acc,
            m,
            [{"role": "user", "content": "Reply with exactly: OK"}],
            max_tokens=64,
            temperature=0.0,
            timeout=25,
        )
        if ok:
            if m != acc["defaultModel"]:
                pool_store.upsert_account({"id": acc["id"], "defaultModel": m})
            break
        if status_code == 402 and is_per_model_prov and not model_override:
            pool_store.mark_account_model_cooldown(acc["id"], m, 24 * 3600, promote_next=False)
            continue
        if status_code == 429 and acc["providerId"] == "modelscope" and not model_override:
            if _isolate_per_model_429(acc, m, err_txt, 0):
                continue
            break
        if status_code not in (404, 410, 429, 503):
            break

    reply_txt, pt, ct, tt = _extract_reply_and_tokens(resp_json) if ok else ("", 0, 0, 0)
    is_rl = status_code == 429 or "rate limit" in err_txt.lower()
    pool_store.record_account_call_outcome(
        acc["id"],
        ok=ok,
        status_code=status_code,
        latency_ms=latency_ms,
        tokens=tt,
        error=err_txt,
        cooldown_sec=90 if is_rl else 0,
        is_probe=True,
    )
    return {
        "ok": ok,
        "accountId": acc["id"],
        "alias": acc["alias"],
        "providerId": acc["providerId"],
        "model": used_model,
        "httpStatus": status_code,
        "latencyMs": latency_ms,
        "reply": (reply_txt or "OK")[:80] if ok else "",
        "tokens": tt,
        "error": err_txt,
        "checkedAt": pool_store.iso_now(),
    }


def batch_probe_accounts(account_ids: list[str]) -> dict[str, Any]:
    ids = [str(x).strip() for x in account_ids if str(x).strip()]
    if not ids:
        ids = [a["id"] for a in pool_store.list_accounts_ui() if a.get("enabled")]
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(ids)))) as ex:
        futs = [ex.submit(probe_account, aid) for aid in ids]
        for fut in concurrent.futures.as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as exc:
                results.append({"ok": False, "error": str(exc)[:160]})
    ok_n = sum(1 for r in results if r.get("ok"))
    return {"ok": True, "total": len(results), "healthy": ok_n, "failed": len(results) - ok_n, "results": results}


# ─────────────────────────────────────────────────────────────────────────────
# Concurrent Batch Prompt Runner (批量并发跑数)
# ─────────────────────────────────────────────────────────────────────────────

def _persist_batch_job(job: dict[str, Any]) -> None:
    try:
        pool_store.BATCH_DIR.mkdir(parents=True, exist_ok=True)
        path = pool_store.BATCH_DIR / f"{job['id']}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _load_saved_jobs(limit: int = 20) -> list[dict[str, Any]]:
    if not pool_store.BATCH_DIR.is_dir():
        return []
    files = sorted(pool_store.BATCH_DIR.glob("job_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict[str, Any]] = []
    for f in files[:limit]:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("id"):
                out.append(d)
        except Exception:
            continue
    return out


def list_batch_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with _JOBS_LOCK:
        mem_ids = set(_BATCH_JOBS.keys())
        all_jobs = list(_BATCH_JOBS.values())
    for saved in _load_saved_jobs(limit=limit):
        if saved["id"] not in mem_ids:
            all_jobs.append(saved)
    all_jobs.sort(key=lambda j: str(j.get("createdAt") or ""), reverse=True)
    summaries = []
    for j in all_jobs[:limit]:
        summaries.append({k: v for k, v in j.items() if k != "rows"})
    return summaries


def get_batch_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        if job_id in _BATCH_JOBS:
            return dict(_BATCH_JOBS[job_id])
    path = pool_store.BATCH_DIR / f"{job_id}.json"
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def cancel_batch_job(job_id: str) -> dict[str, Any]:
    removed_queued = scheduler.SCHEDULER.cancel_queued_batch_job(job_id)
    with _JOBS_LOCK:
        ev = _JOB_CANCEL_EVENTS.get(job_id)
        if removed_queued:
            if ev:
                ev.set()
            _JOB_CANCEL_EVENTS.pop(job_id, None)
            job = _BATCH_JOBS.get(job_id)
            if job:
                job["status"] = "cancelled"
                job["queuePosition"] = 0
                job["finishedAt"] = pool_store.iso_now()
                _persist_batch_job(job)
            return {"ok": True, "id": job_id, "message": "已取消排队中的批量任务"}
        if ev:
            ev.set()
            return {"ok": True, "id": job_id, "message": "已发送停止信号"}
    return {"ok": False, "error": "该任务未在运行或排队中"}


def start_batch_job(payload: dict[str, Any]) -> dict[str, Any]:
    _sync_scheduler_config(pool_store.load_settings())
    raw_inputs = payload.get("inputs")
    if isinstance(raw_inputs, str):
        items = [l.strip() for l in raw_inputs.splitlines() if l.strip()]
    elif isinstance(raw_inputs, list):
        items = [str(x).strip() for x in raw_inputs if str(x).strip()]
    else:
        items = []

    if not items:
        return {"ok": False, "error": "请提供至少 1 条批量输入（每行一条）"}
    if len(items) > 500:
        return {"ok": False, "error": "单次批量任务最多支持 500 条输入"}

    job_id = f"job_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    name = str(payload.get("name") or f"批量任务 {pool_store.now_shanghai().strftime('%H:%M:%S')}").strip()
    route_model = str(payload.get("routeModel") or "auto:free").strip()
    account_ids = [str(x).strip() for x in (payload.get("accountIds") or []) if str(x).strip()] or None
    system_prompt = str(payload.get("systemPrompt") or "").strip()
    prompt_tpl = str(payload.get("promptTemplate") or "{{input}}").strip() or "{{input}}"
    concurrency = max(1, min(8, int(payload.get("concurrency") or 3)))
    max_tokens = max(16, min(8192, int(payload.get("maxTokens") or 800)))
    temperature = float(payload.get("temperature") if payload.get("temperature") is not None else 0.4)

    rows = [
        {
            "idx": i,
            "input": txt,
            "status": "pending",
            "output": "",
            "error": "",
            "routedAlias": "",
            "actualModel": "",
            "latencyMs": 0,
            "tokens": 0,
            "attempts": 0,
        }
        for i, txt in enumerate(items, 1)
    ]

    job: dict[str, Any] = {
        "id": job_id,
        "name": name,
        "status": "queued",
        "queuePosition": 0,
        "routeModel": route_model,
        "accountIds": account_ids or [],
        "systemPrompt": system_prompt,
        "promptTemplate": prompt_tpl,
        "concurrency": concurrency,
        "maxTokens": max_tokens,
        "temperature": temperature,
        "total": len(rows),
        "completed": 0,
        "succeeded": 0,
        "failed": 0,
        "totalTokens": 0,
        "providerUsage": {},
        "createdAt": pool_store.iso_now(),
        "startedAt": "",
        "finishedAt": "",
        "durationMs": 0,
        "rows": rows,
    }

    cancel_ev = threading.Event()
    with _JOBS_LOCK:
        _BATCH_JOBS[job_id] = job
        _JOB_CANCEL_EVENTS[job_id] = cancel_ev
    _persist_batch_job(job)

    def _run_job() -> None:
        t0 = time.time()
        try:
            with _JOBS_LOCK:
                if cancel_ev.is_set():
                    job["status"] = "cancelled"
                    job["queuePosition"] = 0
                    job["finishedAt"] = pool_store.iso_now()
                    _persist_batch_job(job)
                    _JOB_CANCEL_EVENTS.pop(job_id, None)
                    return
                job["status"] = "running"
                job["queuePosition"] = 0
                job["startedAt"] = pool_store.iso_now()
                _persist_batch_job(job)

            def _process_row(row_idx: int) -> None:
                if cancel_ev.is_set():
                    return
                with _JOBS_LOCK:
                    row = job["rows"][row_idx]
                    row["status"] = "running"
                user_content = prompt_tpl.replace("{{input}}", row["input"]) if "{{input}}" in prompt_tpl else f"{prompt_tpl}\n\n{row['input']}"
                msgs: list[dict[str, str]] = []
                if system_prompt:
                    msgs.append({"role": "system", "content": system_prompt})
                msgs.append({"role": "user", "content": user_content})

                st_code, resp = route_chat_completion(
                    {
                        "model": route_model,
                        "messages": msgs,
                        "max_tokens": max_tokens,
                        "temperature": temperature,
                    },
                    account_ids=account_ids,
                    source_tag=f"batch:{job_id}",
                    priority="low",
                )
                with _JOBS_LOCK:
                    row = job["rows"][row_idx]
                    if st_code == 200:
                        txt, _, _, tt = _extract_reply_and_tokens(resp)
                        meta = resp.get("x_cockpit") or {}
                        alias = str(meta.get("routedAlias") or "")
                        row["status"] = "ok"
                        row["output"] = txt
                        row["routedAlias"] = alias
                        row["actualModel"] = str(meta.get("actualModel") or "")
                        row["latencyMs"] = int(meta.get("latencyMs") or 0)
                        row["tokens"] = tt
                        row["attempts"] = int(meta.get("attempts") or 1)
                        job["succeeded"] += 1
                        job["totalTokens"] += tt
                        if alias:
                            job["providerUsage"][alias] = int(job["providerUsage"].get(alias) or 0) + 1
                    else:
                        err_msg = str((resp.get("error") or {}).get("message") or f"HTTP {st_code}")
                        row["status"] = "error"
                        row["error"] = err_msg[:240]
                        job["failed"] += 1
                    job["completed"] += 1
                    _persist_batch_job(job)

            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as ex:
                futs = [ex.submit(_process_row, i) for i in range(len(rows))]
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        fut.result()
                    except Exception:
                        pass

            with _JOBS_LOCK:
                job["status"] = "cancelled" if cancel_ev.is_set() else "done"
                job["queuePosition"] = 0
                job["finishedAt"] = pool_store.iso_now()
                job["durationMs"] = int((time.time() - t0) * 1000)
                _persist_batch_job(job)
                _JOB_CANCEL_EVENTS.pop(job_id, None)
        finally:
            scheduler.SCHEDULER.finish_batch_job(job_id)

    def _launch() -> None:
        threading.Thread(target=_run_job, daemon=True, name=f"batch-{job_id}").start()

    started_now, qpos = scheduler.SCHEDULER.enqueue_batch_job(job_id, _launch)
    with _JOBS_LOCK:
        if started_now:
            job["status"] = "running"
            job["queuePosition"] = 0
        else:
            job["status"] = "queued"
            job["queuePosition"] = qpos
        _persist_batch_job(job)
        snap = dict(job)
    return {"ok": True, "job": snap}


# ─────────────────────────────────────────────────────────────────────────────
# Multi-Model Parallel Blind Arena (同题多模型并发对比)
# ─────────────────────────────────────────────────────────────────────────────

def run_arena(payload: dict[str, Any]) -> dict[str, Any]:
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "请输入对比测试 Prompt"}
    system_prompt = str(payload.get("systemPrompt") or "").strip()
    max_tokens = max(32, min(4096, int(payload.get("maxTokens") or 700)))
    temperature = float(payload.get("temperature") if payload.get("temperature") is not None else 0.5)

    targets = payload.get("targets") or []
    if not isinstance(targets, list) or not targets:
        # Default: pick up to 4 distinct enabled accounts
        accs = [a for a in pool_store.list_accounts_ui() if a.get("enabled")][:4]
        targets = [{"accountId": a["id"], "model": a["defaultModel"]} for a in accs]
    if not targets:
        return {"ok": False, "error": "没有可参与对比的启用账号"}

    msgs: list[dict[str, str]] = []
    if system_prompt:
        msgs.append({"role": "system", "content": system_prompt})
    msgs.append({"role": "user", "content": prompt})

    def _run_one(tgt: dict[str, Any]) -> dict[str, Any]:
        aid = str(tgt.get("accountId") or "").strip()
        acc = pool_store.get_account_secret(aid)
        if not acc:
            return {"ok": False, "accountId": aid, "error": "账号不存在"}
        model = str(tgt.get("model") or acc["defaultModel"]).strip()
        ok, status_code, resp_json, err_txt, latency_ms = _call_upstream_chat(
            acc,
            model,
            msgs,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=45,
        )
        reply_txt, pt, ct, tt = _extract_reply_and_tokens(resp_json) if ok else ("", 0, 0, 0)
        pool_store.record_account_call_outcome(
            acc["id"],
            ok=ok,
            status_code=status_code,
            latency_ms=latency_ms,
            tokens=tt,
            error=err_txt,
            cooldown_sec=90 if status_code == 429 else 0,
        )
        pool_store.append_request_log(
            {
                "id": f"req_{uuid.uuid4().hex[:10]}",
                "ts": pool_store.iso_now(),
                "source": "arena",
                "requestedModel": model,
                "routedAccountId": acc["id"],
                "routedAlias": acc["alias"],
                "providerId": acc["providerId"],
                "actualModel": model,
                "ok": ok,
                "status": status_code,
                "latencyMs": latency_ms,
                "promptTokens": pt,
                "completionTokens": ct,
                "totalTokens": tt,
                "attempts": 1,
                "failoverCount": 0,
                "error": err_txt[:180],
                "preview": reply_txt[:90],
            }
        )
        return {
            "ok": ok,
            "accountId": acc["id"],
            "alias": acc["alias"],
            "providerId": acc["providerId"],
            "providerName": acc["providerName"],
            "model": model,
            "status": status_code,
            "latencyMs": latency_ms,
            "promptTokens": pt,
            "completionTokens": ct,
            "totalTokens": tt,
            "output": reply_txt,
            "error": err_txt,
        }

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(targets))) as ex:
        futs = [ex.submit(_run_one, t) for t in targets[:8]]
        for fut in futs:
            try:
                results.append(fut.result())
            except Exception as exc:
                results.append({"ok": False, "error": str(exc)[:180]})

    results.sort(key=lambda r: (0 if r.get("ok") else 1, int(r.get("latencyMs") or 99999)))
    return {"ok": True, "ranAt": pool_store.iso_now(), "prompt": prompt, "results": results}

#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Zero-Dependency Python Client (Stdlib Only)
==================================================================
Local multi-provider free LLM pool gateway client for any Python 3.10+ script.

Canonical source: `sdk/tokenspring.py`

Quick start:
  import sys; sys.path.insert(0, "./sdk")
  from tokenspring import chat, chat_json, stream, batch, daily_review, is_available
  print(chat("用一句话介绍算力泉")["text"])
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

DEFAULT_BASE_URL = "http://127.0.0.1:8789"
DEFAULT_API_KEY = "sk-tokenspring-local"
DEFAULT_MODEL = "auto:free"

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


class TokenSpringError(RuntimeError):
    def __init__(self, message: str, *, status: int = 0, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


def _normalize_base_url(raw: str | None) -> str:
    u = str(raw or DEFAULT_BASE_URL).strip().rstrip("/")
    if u.endswith("/v1"):
        u = u[:-3]
    return u or DEFAULT_BASE_URL


def _opener_for_url(url: str) -> urllib.request.OpenerDirector:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host in _LOCAL_HOSTS:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def _build_messages(prompt_or_messages: str | list[dict[str, Any]], system: str | None = None) -> list[dict[str, Any]]:
    if isinstance(prompt_or_messages, list):
        msgs = [dict(m) for m in prompt_or_messages]
    else:
        msgs = [{"role": "user", "content": str(prompt_or_messages or "")}]
    if system and (not msgs or msgs[0].get("role") != "system"):
        msgs.insert(0, {"role": "system", "content": str(system)})
    return msgs


def extract_json(raw_text: str) -> Any:
    """Parse JSON from raw text, markdown code fences, or prose containing a JSON object/array."""
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("Empty model response; expected JSON")
    try:
        return json.loads(text)
    except Exception:
        pass

    m = _FENCE_RE.search(text)
    if m and m.group(1):
        try:
            return json.loads(m.group(1).strip())
        except Exception:
            pass

    o_idx = text.find("{")
    a_idx = text.find("[")
    if o_idx == -1:
        start_idx = a_idx
    elif a_idx == -1:
        start_idx = o_idx
    else:
        start_idx = min(o_idx, a_idx)

    if start_idx >= 0:
        open_ch = text[start_idx]
        close_ch = "}" if open_ch == "{" else "]"
        depth = 0
        in_str = False
        escaped = False
        for i in range(start_idx, len(text)):
            ch = text[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return json.loads(text[start_idx : i + 1])

    raise ValueError(f"Could not parse JSON from model output: {text[:180]}")


class TokenSpringClient:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        default_model: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.base_url = _normalize_base_url(base_url or os.environ.get("TOKENSPRING_URL") or DEFAULT_BASE_URL)
        self.v1_url = f"{self.base_url}/v1"
        env_key = os.environ.get("TOKENSPRING_API_KEY")
        self.api_key = str(api_key if api_key is not None else (env_key if env_key is not None else DEFAULT_API_KEY)).strip()
        self.default_model = str(default_model or os.environ.get("TOKENSPRING_MODEL") or DEFAULT_MODEL).strip()
        self.timeout = float(timeout) if timeout and timeout > 0 else 90.0

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        if extra:
            for k, v in extra.items():
                if v is not None and str(v).strip():
                    h[str(k)] = str(v).strip()
        return h

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> tuple[Any, dict[str, str]]:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data_bytes, headers=self._headers(extra_headers), method=method)
        opener = _opener_for_url(url)
        try:
            with opener.open(req, timeout=timeout or self.timeout) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if expect_json:
                    return (json.loads(raw_text) if raw_text else {}), hdrs
                return raw_text, hdrs
        except urllib.error.HTTPError as exc:
            err_raw = exc.read().decode("utf-8", errors="replace")
            payload: Any = err_raw
            msg = err_raw[:240]
            try:
                parsed = json.loads(err_raw)
                payload = parsed
                if isinstance(parsed, dict):
                    err_obj = parsed.get("error")
                    if isinstance(err_obj, dict):
                        msg = str(err_obj.get("message") or msg)
                    elif err_obj:
                        msg = str(err_obj)
            except Exception:
                pass
            raise TokenSpringError(
                f"TokenSpring {method} {path} failed ({exc.code}): {msg}",
                status=int(exc.code),
                payload=payload,
            ) from exc
        except Exception as exc:
            raise TokenSpringError(f"TokenSpring {method} {path} failed: {exc}") from exc

    def health(self, *, timeout: float = 3.0) -> dict[str, Any]:
        data, _ = self._request("GET", "/health", timeout=timeout)
        return data

    def is_available(self, *, timeout: float = 1.5, require_healthy: bool = False) -> bool:
        try:
            h = self.health(timeout=timeout)
            if not isinstance(h, dict) or not h.get("ok"):
                return False
            if require_healthy:
                return int((h.get("summary") or {}).get("healthyAccounts") or 0) > 0
            return True
        except Exception:
            return False

    def models(self, *, timeout: float = 10.0) -> dict[str, Any]:
        data, _ = self._request("GET", "/v1/models", timeout=timeout)
        return data

    def manifest(self, *, timeout: float = 10.0) -> dict[str, Any]:
        data, _ = self._request("GET", "/api/agent/manifest", timeout=timeout)
        return data

    def llms_txt(self, *, timeout: float = 10.0) -> str:
        text, _ = self._request("GET", "/llms.txt", timeout=timeout, expect_json=False)
        return str(text)

    def _build_chat_payload(
        self,
        prompt_or_messages: str | list[dict[str, Any]],
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        top_p: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        response_format: dict[str, Any] | None = None,
        stop: str | list[str] | None = None,
        seed: int | None = None,
        extra: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model or self.default_model or DEFAULT_MODEL,
            "messages": _build_messages(prompt_or_messages, system),
            "stream": bool(stream),
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if top_p is not None:
            payload["top_p"] = top_p
        if tools is not None:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if response_format is not None:
            payload["response_format"] = response_format
        if stop is not None:
            payload["stop"] = stop
        if seed is not None:
            payload["seed"] = seed
        if extra:
            payload.update(extra)
        return payload

    def chat(
        self,
        prompt_or_messages: str | list[dict[str, Any]],
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        top_p: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        response_format: dict[str, Any] | None = None,
        stop: str | list[str] | None = None,
        seed: int | None = None,
        priority: str | None = None,
        extra: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        payload = self._build_chat_payload(
            prompt_or_messages,
            model=model,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            tools=tools,
            tool_choice=tool_choice,
            response_format=response_format,
            stop=stop,
            seed=seed,
            extra=extra,
            stream=False,
        )
        eh = {"X-TokenSpring-Priority": priority} if priority else None
        data, hdrs = self._request("POST", "/v1/chat/completions", body=payload, extra_headers=eh, timeout=timeout or self.timeout)
        choices = data.get("choices") if isinstance(data, dict) else []
        choice = choices[0] if isinstance(choices, list) and choices else {}
        msg = choice.get("message") if isinstance(choice, dict) else {}
        if not isinstance(msg, dict):
            msg = {}
        content = msg.get("content") if isinstance(msg.get("content"), str) else ""
        reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        route = (data.get("x_tokenspring") or data.get("x_cockpit") or {}) if isinstance(data, dict) else {}
        return {
            "text": content or reasoning,
            "content": content,
            "reasoning": reasoning,
            "toolCalls": msg.get("tool_calls"),
            "finishReason": choice.get("finish_reason") if isinstance(choice, dict) else None,
            "model": route.get("actualModel") or hdrs.get("x-tokenspring-model") or data.get("model") or payload["model"],
            "provider": route.get("providerId") or hdrs.get("x-tokenspring-provider") or "",
            "account": route.get("routedAlias") or hdrs.get("x-tokenspring-account") or "",
            "billing": route.get("billing") or hdrs.get("x-tokenspring-billing") or "free",
            "usage": data.get("usage"),
            "route": route,
            "raw": data,
        }

    def chat_json(
        self,
        prompt_or_messages: str | list[dict[str, Any]],
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float = 0.1,
        retries: int = 1,
        **kwargs: Any,
    ) -> dict[str, Any]:
        base_sys = str(system or "").strip()
        json_rule = "Return ONLY valid JSON with no markdown prose outside the JSON object or array."
        eff_sys = (
            base_sys if (base_sys and "json" in base_sys.lower())
            else (f"{base_sys}\n{json_rule}" if base_sys else json_rule)
        )
        current: str | list[dict[str, Any]] = prompt_or_messages
        last_err: Exception | None = None
        for attempt in range(max(0, int(retries)) + 1):
            res = self.chat(current, model=model, system=eff_sys, temperature=temperature, **kwargs)
            try:
                parsed = extract_json(res["text"])
                return {**res, "data": parsed}
            except Exception as exc:
                last_err = exc
                if attempt < retries:
                    current = [
                        *_build_messages(prompt_or_messages, eff_sys),
                        {"role": "assistant", "content": res.get("text") or ""},
                        {"role": "user", "content": "Your previous reply was not valid JSON. Output ONLY valid RFC 8259 JSON."},
                    ]
        assert last_err is not None
        raise last_err

    def stream(
        self,
        prompt_or_messages: str | list[dict[str, Any]],
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        top_p: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        response_format: dict[str, Any] | None = None,
        stop: str | list[str] | None = None,
        seed: int | None = None,
        priority: str | None = None,
        extra: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Iterator[dict[str, Any]]:
        payload = self._build_chat_payload(
            prompt_or_messages,
            model=model,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            tools=tools,
            tool_choice=tool_choice,
            response_format=response_format,
            stop=stop,
            seed=seed,
            extra=extra,
            stream=True,
        )
        url = f"{self.base_url}/v1/chat/completions"
        eh = {"X-TokenSpring-Priority": priority} if priority else None
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(eh),
            method="POST",
        )
        opener = _opener_for_url(url)
        try:
            resp = opener.open(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode("utf-8", errors="replace")
            raise TokenSpringError(
                f"TokenSpring stream failed ({exc.code}): {err_txt[:240]}",
                status=int(exc.code),
                payload=err_txt,
            ) from exc
        except Exception as exc:
            raise TokenSpringError(f"TokenSpring stream failed: {exc}") from exc

        with resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            hdr_provider = hdrs.get("x-tokenspring-provider", "")
            hdr_model = hdrs.get("x-tokenspring-model", "")
            hdr_billing = hdrs.get("x-tokenspring-billing", "free")
            while True:
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    break
                try:
                    obj = json.loads(data_str)
                except Exception:
                    continue
                choices = obj.get("choices") or []
                choice = choices[0] if isinstance(choices, list) and choices else {}
                delta_obj = choice.get("delta") if isinstance(choice, dict) else {}
                if not isinstance(delta_obj, dict):
                    delta_obj = {}
                yield {
                    "delta": delta_obj.get("content") if isinstance(delta_obj.get("content"), str) else "",
                    "reasoning": str(delta_obj.get("reasoning_content") or delta_obj.get("reasoning") or ""),
                    "toolCalls": delta_obj.get("tool_calls"),
                    "finishReason": choice.get("finish_reason") if isinstance(choice, dict) else None,
                    "usage": obj.get("usage"),
                    "provider": hdr_provider,
                    "model": hdr_model or obj.get("model") or payload["model"],
                    "billing": hdr_billing,
                    "raw": obj,
                }

    def batch(
        self,
        inputs: list[str] | str,
        *,
        prompt_template: str = "{{input}}",
        model: str | None = None,
        system: str | None = None,
        name: str = "sdk-batch",
        concurrency: int = 3,
        max_tokens: int = 800,
        temperature: float = 0.4,
        account_ids: list[str] | None = None,
        wait: bool = True,
        poll_interval: float = 1.0,
        timeout: float = 600.0,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": name,
            "routeModel": model or self.default_model or DEFAULT_MODEL,
            "promptTemplate": prompt_template,
            "systemPrompt": system or "",
            "inputs": inputs,
            "concurrency": int(concurrency),
            "maxTokens": int(max_tokens),
            "temperature": float(temperature),
        }
        if account_ids:
            body["accountIds"] = account_ids
        started, _ = self._request("POST", "/api/batch/start", body=body, timeout=30.0)
        if not started.get("ok") or not (started.get("job") or {}).get("id"):
            raise TokenSpringError(str(started.get("error") or "Failed to start batch job"), payload=started)

        latest = started["job"]
        job_id = latest["id"]
        if not wait:
            return latest

        deadline = time.time() + float(timeout)
        step = max(0.25, float(poll_interval))
        while latest.get("status") in ("running", "pending", "queued"):
            if time.time() > deadline:
                raise TokenSpringError(f"TokenSpring batch job {job_id} timed out after {timeout}s")
            time.sleep(step)
            polled, _ = self._request("GET", f"/api/batch/job?id={urllib.parse.quote(job_id)}", timeout=15.0)
            if polled.get("job"):
                latest = polled["job"]
                if on_progress is not None:
                    on_progress(latest)
        return latest

    def arena(
        self,
        prompt: str,
        *,
        system: str | None = None,
        targets: list[dict[str, Any]] | None = None,
        max_tokens: int = 700,
        temperature: float = 0.5,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "prompt": str(prompt or ""),
            "systemPrompt": system or "",
            "maxTokens": int(max_tokens),
            "temperature": float(temperature),
        }
        if targets:
            body["targets"] = targets
        data, _ = self._request("POST", "/api/arena/run", body=body, timeout=timeout)
        return data

    def daily_review(
        self,
        *,
        date: str | None = None,
        fmt: str = "json",
        save: bool = False,
        timeout: float = 15.0,
    ) -> dict[str, Any] | str:
        params: dict[str, str] = {"format": fmt.lower()}
        if date:
            params["date"] = str(date)
        if save:
            params["save"] = "1"
        q = urllib.parse.urlencode(params)
        expect_json = fmt.lower() not in ("md", "markdown")
        data, _ = self._request("GET", f"/api/review/daily?{q}", timeout=timeout, expect_json=expect_json)
        return data

    def list_reviews(self, *, limit: int = 30, timeout: float = 10.0) -> dict[str, Any]:
        data, _ = self._request("GET", f"/api/reviews?limit={int(limit)}", timeout=timeout)
        return data

    def discovery_status(self, *, timeout: float = 10.0) -> dict[str, Any]:
        data, _ = self._request("GET", "/api/discovery/status", timeout=timeout)
        return data

    def run_discovery(
        self,
        *,
        sync_connected: bool = True,
        probe_new_models: bool = True,
        auto_enroll_keyless: bool = True,
        save_digest: bool = False,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        data, _ = self._request(
            "POST",
            "/api/discovery/run",
            body={
                "syncConnected": bool(sync_connected),
                "probeNewModels": bool(probe_new_models),
                "autoEnrollKeyless": bool(auto_enroll_keyless),
                "saveDigest": bool(save_digest),
            },
            timeout=timeout,
        )
        return data

    def activate_discovered(self, provider_id: str, *, enroll_if_keyless: bool = True, timeout: float = 15.0) -> dict[str, Any]:
        data, _ = self._request(
            "POST",
            "/api/discovery/activate",
            body={"providerId": str(provider_id), "enrollIfKeyless": bool(enroll_if_keyless)},
            timeout=timeout,
        )
        return data


def create_client(
    base_url: str | None = None,
    api_key: str | None = None,
    default_model: str | None = None,
    timeout: float = 90.0,
) -> TokenSpringClient:
    return TokenSpringClient(base_url=base_url, api_key=api_key, default_model=default_model, timeout=timeout)


def _default_client() -> TokenSpringClient:
    return TokenSpringClient()


def health(*, timeout: float = 3.0) -> dict[str, Any]:
    return _default_client().health(timeout=timeout)


def is_available(*, timeout: float = 1.5, require_healthy: bool = False) -> bool:
    return _default_client().is_available(timeout=timeout, require_healthy=require_healthy)


def models(*, timeout: float = 10.0) -> dict[str, Any]:
    return _default_client().models(timeout=timeout)


def manifest(*, timeout: float = 10.0) -> dict[str, Any]:
    return _default_client().manifest(timeout=timeout)


def llms_txt(*, timeout: float = 10.0) -> str:
    return _default_client().llms_txt(timeout=timeout)


def chat(prompt_or_messages: str | list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    return _default_client().chat(prompt_or_messages, **kwargs)


def chat_json(prompt_or_messages: str | list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    return _default_client().chat_json(prompt_or_messages, **kwargs)


def stream(prompt_or_messages: str | list[dict[str, Any]], **kwargs: Any) -> Iterator[dict[str, Any]]:
    return _default_client().stream(prompt_or_messages, **kwargs)


def batch(inputs: list[str] | str, **kwargs: Any) -> dict[str, Any]:
    return _default_client().batch(inputs, **kwargs)


def arena(prompt: str, **kwargs: Any) -> dict[str, Any]:
    return _default_client().arena(prompt, **kwargs)


def daily_review(**kwargs: Any) -> dict[str, Any] | str:
    return _default_client().daily_review(**kwargs)


def list_reviews(**kwargs: Any) -> dict[str, Any]:
    return _default_client().list_reviews(**kwargs)

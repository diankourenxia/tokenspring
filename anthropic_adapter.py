#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Anthropic Messages API (`/v1/messages`) Adapter
======================================================================
Translates Anthropic `/v1/messages` requests (used natively by Claude Code and
Anthropic SDKs) into TokenSpring's OpenAI-compatible routing & true-streaming
engine, including system blocks, vision blocks, `tools`/`tool_choice`,
`tool_use`/`tool_result`, and Anthropic SSE streaming events.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Callable

import gateway_engine


def _map_anthropic_model(requested_model: str) -> str:
    req = str(requested_model or "").strip()
    if not req:
        return "auto:agent"
    if req.startswith(("auto:", "account:", "provider:")) or "::" in req:
        return req
    resolved = gateway_engine.resolve_model_alias(req)
    if resolved != req:
        return resolved
    if req.lower().startswith("claude"):
        return "auto:agent"
    return req


def _sanitize_tool_schema(schema: Any) -> dict[str, Any]:
    """Strip schema keywords (e.g. $schema) that strict OpenAI-compat upstreams reject."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    cleaned = {k: v for k, v in schema.items() if k not in ("$schema", "$id", "$defs")}
    if "type" not in cleaned:
        cleaned["type"] = "object"
    if cleaned.get("type") == "object" and "properties" not in cleaned:
        cleaned["properties"] = {}
    return cleaned


def _extract_text_blocks(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for blk in val:
            if isinstance(blk, str):
                parts.append(blk)
            elif isinstance(blk, dict) and blk.get("type") == "text":
                parts.append(str(blk.get("text") or ""))
        return "\n".join(p for p in parts if p)
    return ""


def anthropic_to_openai_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert an Anthropic /v1/messages JSON body into an OpenAI /v1/chat/completions body."""
    oai_messages: list[dict[str, Any]] = []

    sys_txt = _extract_text_blocks(payload.get("system"))
    if sys_txt:
        oai_messages.append({"role": "system", "content": sys_txt})

    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip()
        content = msg.get("content")

        if isinstance(content, str):
            oai_messages.append({"role": role, "content": content})
            continue

        if not isinstance(content, list):
            oai_messages.append({"role": role, "content": str(content or "")})
            continue

        if role == "assistant":
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "text":
                    text_parts.append(str(blk.get("text") or ""))
                elif btype == "tool_use":
                    tid = str(blk.get("id") or f"call_{uuid.uuid4().hex[:12]}")
                    tname = str(blk.get("name") or "")
                    tinput = blk.get("input")
                    args_str = json.dumps(tinput if isinstance(tinput, (dict, list)) else {}, ensure_ascii=False)
                    tool_calls.append({
                        "id": tid,
                        "type": "function",
                        "function": {"name": tname, "arguments": args_str},
                    })
            amsg: dict[str, Any] = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else (None if tool_calls else "")}
            if tool_calls:
                amsg["tool_calls"] = tool_calls
            oai_messages.append(amsg)
        else:
            # User role: may contain tool_result blocks (which map to separate role="tool" messages) + text/image parts
            user_parts: list[dict[str, Any]] = []
            plain_texts: list[str] = []
            has_non_text = False
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "tool_result":
                    # Flush any accumulated user content first
                    if user_parts:
                        oai_messages.append({"role": "user", "content": user_parts if has_non_text else "\n".join(plain_texts)})
                        user_parts, plain_texts, has_non_text = [], [], False
                    res_content = blk.get("content")
                    res_text = _extract_text_blocks(res_content) if not isinstance(res_content, str) else res_content
                    oai_messages.append({
                        "role": "tool",
                        "tool_call_id": str(blk.get("tool_use_id") or ""),
                        "content": res_text,
                    })
                elif btype == "text":
                    txt = str(blk.get("text") or "")
                    plain_texts.append(txt)
                    user_parts.append({"type": "text", "text": txt})
                elif btype == "image":
                    src = blk.get("source") or {}
                    if isinstance(src, dict):
                        if src.get("type") == "base64" and src.get("data"):
                            mt = str(src.get("media_type") or "image/png")
                            has_non_text = True
                            user_parts.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{src['data']}"}})
                        elif src.get("type") == "url" and src.get("url"):
                            has_non_text = True
                            user_parts.append({"type": "image_url", "image_url": {"url": str(src["url"])}})
            if user_parts:
                oai_messages.append({"role": "user", "content": user_parts if has_non_text else "\n".join(plain_texts)})

    oai: dict[str, Any] = {
        "model": _map_anthropic_model(str(payload.get("model") or "auto:free")),
        "messages": oai_messages,
        "stream": bool(payload.get("stream")),
    }
    if payload.get("max_tokens") is not None:
        oai["max_tokens"] = int(payload["max_tokens"])
    if payload.get("temperature") is not None:
        oai["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        oai["top_p"] = payload["top_p"]
    if payload.get("stop_sequences"):
        oai["stop"] = payload["stop_sequences"]

    raw_tools = payload.get("tools")
    if isinstance(raw_tools, list) and raw_tools:
        oai_tools = []
        for t in raw_tools:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            oai_tools.append({
                "type": "function",
                "function": {
                    "name": str(t["name"]),
                    "description": str(t.get("description") or "")[:1024],
                    "parameters": _sanitize_tool_schema(t.get("input_schema")),
                },
            })
        if oai_tools:
            oai["tools"] = oai_tools

    tc = payload.get("tool_choice")
    if isinstance(tc, dict):
        tct = str(tc.get("type") or "").lower()
        if tct == "auto":
            oai["tool_choice"] = "auto"
        elif tct == "any":
            oai["tool_choice"] = "required"
        elif tct == "none":
            oai["tool_choice"] = "none"
        elif tct == "tool" and tc.get("name"):
            oai["tool_choice"] = {"type": "function", "function": {"name": str(tc["name"])}}

    return oai


def _map_finish_reason(fr: str | None) -> str:
    m = {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
        "function_call": "tool_use",
        "content_filter": "end_turn",
    }
    return m.get(str(fr or "").lower(), "end_turn")


def openai_to_anthropic_response(oai_resp: dict[str, Any], requested_model: str) -> dict[str, Any]:
    """Convert an OpenAI chat completion JSON into an Anthropic /v1/messages response JSON."""
    choices = oai_resp.get("choices") or []
    choice0 = choices[0] if choices and isinstance(choices[0], dict) else {}
    msg = choice0.get("message") or {}

    blocks: list[dict[str, Any]] = []
    txt = str(msg.get("content") or "")
    if not txt and msg.get("reasoning_content"):
        txt = str(msg.get("reasoning_content") or "")
    if not txt and msg.get("reasoning"):
        txt = str(msg.get("reasoning") or "")
    if txt:
        blocks.append({"type": "text", "text": txt})

    for tc in msg.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            parsed_input = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except Exception:
            parsed_input = {"raw": str(raw_args)}
        if not isinstance(parsed_input, dict):
            parsed_input = {"value": parsed_input}
        blocks.append({
            "type": "tool_use",
            "id": str(tc.get("id") or f"toolu_{uuid.uuid4().hex[:12]}"),
            "name": str(fn.get("name") or ""),
            "input": parsed_input,
        })

    if not blocks:
        blocks.append({"type": "text", "text": ""})

    has_tool_use = any(b.get("type") == "tool_use" for b in blocks)
    stop_reason = _map_finish_reason(choice0.get("finish_reason"))
    if has_tool_use and stop_reason == "end_turn":
        stop_reason = "tool_use"

    usage = oai_resp.get("usage") or {}
    in_tok = int(usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or 0)

    out: dict[str, Any] = {
        "id": f"msg_{uuid.uuid4().hex[:18]}",
        "type": "message",
        "role": "assistant",
        "model": str(requested_model or oai_resp.get("model") or "auto:agent"),
        "content": blocks,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
        },
    }
    if oai_resp.get("x_tokenspring"):
        out["x_tokenspring"] = oai_resp["x_tokenspring"]
    return out


def _anth_event(event_name: str, data: dict[str, Any]) -> bytes:
    return f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def route_anthropic_messages(
    payload: dict[str, Any],
    *,
    priority: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Non-streaming Anthropic /v1/messages execution."""
    req_model = str(payload.get("model") or "auto:free")
    oai_req = anthropic_to_openai_request(payload)
    oai_req["stream"] = False
    st, resp = gateway_engine.route_chat_completion(oai_req, source_tag="anthropic", priority=priority)
    if st != 200:
        err_msg = str(((resp.get("error") or {}).get("message")) if isinstance(resp.get("error"), dict) else resp.get("error") or f"HTTP {st}")
        err_type = "rate_limit_error" if st == 429 else "api_error"
        out_err: dict[str, Any] = {"type": "error", "error": {"type": err_type, "message": err_msg}}
        if isinstance(resp.get("error"), dict) and resp["error"].get("retryAfterSec"):
            out_err["retryAfterSec"] = resp["error"]["retryAfterSec"]
        return st, out_err
    return 200, openai_to_anthropic_response(resp, req_model)


def route_anthropic_messages_stream(
    payload: dict[str, Any],
    write_headers_cb: Callable[[int, str], None],
    write_chunk_cb: Callable[[bytes], None],
    *,
    priority: str | None = None,
) -> tuple[bool, int, dict[str, Any]]:
    """True-streaming Anthropic /v1/messages SSE bridge backed by TokenSpring's OpenAI streaming router."""
    req_model = str(payload.get("model") or "auto:free")
    oai_req = anthropic_to_openai_request(payload)
    oai_req["stream"] = True

    msg_id = f"msg_{uuid.uuid4().hex[:18]}"
    state: dict[str, Any] = {
        "headers_sent": False,
        "text_block_open": False,
        "next_block_index": 0,
        "text_block_index": -1,
        "tool_blocks": {},  # oai tool_call index -> {block_index, id, name}
        "finish_reason": "end_turn",
        "input_tokens": 0,
        "output_tokens": 0,
        "buf": b"",
    }

    def _on_headers(status: int, _ctype: str, extra_headers: dict[str, str] | None = None) -> None:
        if not state["headers_sent"]:
            state["headers_sent"] = True
            try:
                write_headers_cb(status, "text/event-stream; charset=utf-8", extra_headers)  # type: ignore[call-arg]
            except TypeError:
                write_headers_cb(status, "text/event-stream; charset=utf-8")
            write_chunk_cb(
                _anth_event(
                    "message_start",
                    {
                        "type": "message_start",
                        "message": {
                            "id": msg_id,
                            "type": "message",
                            "role": "assistant",
                            "model": req_model,
                            "content": [],
                            "stop_reason": None,
                            "stop_sequence": None,
                            "usage": {"input_tokens": 0, "output_tokens": 0},
                        },
                    },
                )
            )

    def _close_text_block_if_open() -> None:
        if state["text_block_open"]:
            write_chunk_cb(_anth_event("content_block_stop", {"type": "content_block_stop", "index": state["text_block_index"]}))
            state["text_block_open"] = False

    def _handle_oai_chunk(raw_bytes: bytes) -> None:
        state["buf"] += raw_bytes
        while b"\n" in state["buf"]:
            line_b, state["buf"] = state["buf"].split(b"\n", 1)
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                continue
            try:
                obj = json.loads(data_str)
            except Exception:
                continue
            usage = obj.get("usage")
            if isinstance(usage, dict):
                if usage.get("prompt_tokens") is not None:
                    state["input_tokens"] = int(usage.get("prompt_tokens") or 0)
                if usage.get("completion_tokens") is not None:
                    state["output_tokens"] = int(usage.get("completion_tokens") or 0)
            choices = obj.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                continue
            c0 = choices[0]
            if c0.get("finish_reason"):
                state["finish_reason"] = _map_finish_reason(c0.get("finish_reason"))
            delta = c0.get("delta") or {}
            text_piece = delta.get("content")
            if not text_piece and delta.get("reasoning_content"):
                text_piece = delta.get("reasoning_content")
            if not text_piece and delta.get("reasoning"):
                text_piece = delta.get("reasoning")
            if text_piece:
                if not state["text_block_open"]:
                    idx = state["next_block_index"]
                    state["next_block_index"] += 1
                    state["text_block_index"] = idx
                    state["text_block_open"] = True
                    write_chunk_cb(
                        _anth_event(
                            "content_block_start",
                            {"type": "content_block_start", "index": idx, "content_block": {"type": "text", "text": ""}},
                        )
                    )
                write_chunk_cb(
                    _anth_event(
                        "content_block_delta",
                        {"type": "content_block_delta", "index": state["text_block_index"], "delta": {"type": "text_delta", "text": str(text_piece)}},
                    )
                )

            for tc in delta.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                tc_i = int(tc.get("index") or 0)
                fn = tc.get("function") or {}
                if tc_i not in state["tool_blocks"]:
                    _close_text_block_if_open()
                    bidx = state["next_block_index"]
                    state["next_block_index"] += 1
                    tid = str(tc.get("id") or f"toolu_{uuid.uuid4().hex[:12]}")
                    tname = str(fn.get("name") or "")
                    state["tool_blocks"][tc_i] = {"block_index": bidx, "id": tid, "name": tname}
                    write_chunk_cb(
                        _anth_event(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": bidx,
                                "content_block": {"type": "tool_use", "id": tid, "name": tname, "input": {}},
                            },
                        )
                    )
                arg_piece = fn.get("arguments")
                if arg_piece:
                    bidx = state["tool_blocks"][tc_i]["block_index"]
                    write_chunk_cb(
                        _anth_event(
                            "content_block_delta",
                            {"type": "content_block_delta", "index": bidx, "delta": {"type": "input_json_delta", "partial_json": str(arg_piece)}},
                        )
                    )

    ok, st, info = gateway_engine.route_chat_completion_stream(
        oai_req,
        _on_headers,
        _handle_oai_chunk,
        source_tag="anthropic",
        priority=priority,
    )
    if state["headers_sent"]:
        _close_text_block_if_open()
        for tb in sorted(state["tool_blocks"].values(), key=lambda x: x["block_index"]):
            write_chunk_cb(_anth_event("content_block_stop", {"type": "content_block_stop", "index": tb["block_index"]}))
        final_stop = state["finish_reason"]
        if state["tool_blocks"] and final_stop == "end_turn":
            final_stop = "tool_use"
        write_chunk_cb(
            _anth_event(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": final_stop, "stop_sequence": None},
                    "usage": {"output_tokens": state["output_tokens"]},
                },
            )
        )
        write_chunk_cb(_anth_event("message_stop", {"type": "message_stop"}))
        return True, 200, info

    err_msg = str(((info.get("error") or {}).get("message")) if isinstance(info.get("error"), dict) else info.get("error") or f"HTTP {st}")
    err_type = "rate_limit_error" if st == 429 else "api_error"
    out_err: dict[str, Any] = {"type": "error", "error": {"type": err_type, "message": err_msg}}
    if isinstance(info.get("error"), dict) and info["error"].get("retryAfterSec"):
        out_err["retryAfterSec"] = info["error"]["retryAfterSec"]
    return False, st, out_err

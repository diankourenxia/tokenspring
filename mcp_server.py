#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Zero-Dependency MCP Server (Stdio + In-Process JSON-RPC Handler)
======================================================================================
Exposes TokenSpring's multi-provider free LLM pool, curated S/A model catalog,
quality audit, continuous discovery, and retired-provider blocklist to ANY MCP client
(Claude Desktop, Cursor, Windsurf, Cline, Antigravity, Codex, OpenCode).

Two transport modes (zero third-party packages required):
  1. Stdio MCP:  `python3 mcp_server.py`
  2. HTTP MCP:   `POST http://127.0.0.1:8789/mcp`  (wired in `serve.py`)
     Tool list:  `GET  http://127.0.0.1:8789/api/mcp/tools`
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

DEFAULT_API_URL = (os.environ.get("TOKENSPRING_API_URL") or "http://127.0.0.1:8789").rstrip("/")
GIT_REPO_URL = "https://github.com/diankourenxia/tokenspring"
PUBLIC_SHOWCASE_URL = "https://tokenspring.wodeapp.cn"

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

TOOLS: list[dict[str, Any]] = [
    {
        "name": "tokenspring_status",
        "description": "查看算力泉 TokenSpring 网关健康状态、可用免费通道数、今日剩余免费调用容量、质量门槛、MCP/HTTP 接入路径与 GitHub 仓库地址。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "tokenspring_list_models",
        "description": "按模型家族（deepseek/glm/qwen/gemini/gpt-oss/nemotron 等）、线路（cn/global/keyless）、场景（coding/reasoning/fast/vision/giant/longctx）或质量分级（S/A/ALL）检索所有可用免费模型与精确 provider::model 调用名。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "family": {
                    "type": "string",
                    "description": "可选：模型家族 slug，如 deepseek / glm / qwen / gemini / gpt-oss / nemotron / llama / frontier-cn / cohere",
                },
                "region": {
                    "type": "string",
                    "enum": ["all", "cn", "global", "keyless"],
                    "description": "线路筛选：all（全部）/ cn（国内直连）/ global（海外与聚合）/ keyless（免Key直连）",
                },
                "scenario": {
                    "type": "string",
                    "enum": ["", "strong", "coding", "reasoning", "fast", "vision", "giant", "longctx"],
                    "description": "可选：按使用场景筛选",
                },
                "minTier": {
                    "type": "string",
                    "enum": ["S", "A", "ALL"],
                    "description": "质量门槛筛选：S（仅S级旗舰）/ A（S与A级，默认）/ ALL（含B级兜底）",
                },
                "search": {
                    "type": "string",
                    "description": "可选：平台名或模型名模糊关键词",
                },
                "onlyHealthy": {
                    "type": "boolean",
                    "description": "是否仅返回当前健康在线的通道（默认 false）",
                },
                "format": {
                    "type": "string",
                    "enum": ["json", "markdown"],
                    "description": "返回格式：json（默认）或 markdown 表格",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tokenspring_chat",
        "description": "通过算力泉本地聚合网关零成本调用免费大模型。支持虚拟智能路由（auto:free / auto:strong / auto:cn-free / auto:agent / auto:daily-free）或精确指定 provider::model（如 tencent-tokenhub::deepseek-v4.1-flash-1214）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "用户提问或任务提示词",
                },
                "system": {
                    "type": "string",
                    "description": "可选：system 指令",
                },
                "model": {
                    "type": "string",
                    "description": "模型名或虚拟路由，默认 auto:free（高要求推荐 auto:strong，国内低延迟推荐 auto:cn-free）",
                },
                "temperature": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 2,
                    "description": "采样温度（默认 0.4）",
                },
                "maxTokens": {
                    "type": "integer",
                    "minimum": 16,
                    "maximum": 8192,
                    "description": "最大输出 Token 数（默认 1024）",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tokenspring_quality_audit",
        "description": "审计当前算力池各通道的模型质量分级（S/A/B/C/BLOCK）、生效门槛与自动剔除的弱模型列表。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "tokenspring_discover",
        "description": "查看或触发持续免费模型发掘引擎，获取全网最新免绑卡 / 免 Key 免费模型机会榜与已同步新模型记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "runNow": {
                    "type": "boolean",
                    "description": "是否立即执行一次在线扫描（默认 false，直接读最新缓存）",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tokenspring_retired_providers",
        "description": "获取已实测确认停止免费 API 或强制要求充值/付费的平台黑名单及实测原因（如 Mistral、Runcrate、AIHubMix 10次限免等），避免浪费时间。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


def _http_json(method: str, url: str, payload: dict[str, Any] | None = None, timeout: float = 45.0) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    gw_key = os.environ.get("TOKENSPRING_API_KEY") or "ts-local"
    headers["Authorization"] = f"Bearer {gw_key}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"HTTP {exc.code}: {raw}") from exc
    except Exception as exc:
        raise RuntimeError(f"TokenSpring 请求失败 ({url}): {exc}") from exc


def _http_text(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(url, headers={"Accept": "text/markdown,text/plain,*/*"}, method="GET")
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _filter_catalog(cat: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    fam = str(args.get("family") or "").strip().lower()
    region = str(args.get("region") or "all").strip().lower()
    scenario = str(args.get("scenario") or "").strip().lower()
    min_tier = str(args.get("minTier") or "A").strip().upper()
    search = str(args.get("search") or "").strip().lower()
    only_healthy = bool(args.get("onlyHealthy"))

    matches: list[dict[str, Any]] = []
    for pl in cat.get("platforms") or []:
        if only_healthy and not pl.get("healthy"):
            continue
        if region == "cn" and not pl.get("cnDirect"):
            continue
        if region == "global" and pl.get("cnDirect"):
            continue
        if region == "keyless" and not pl.get("isKeyless"):
            continue

        models = list(pl.get("activeModels") or [])
        if min_tier == "ALL":
            models.extend([m for m in (pl.get("filteredModels") or []) if m.get("tier") == "B"])
        elif min_tier == "S":
            models = [m for m in models if m.get("tier") == "S"]

        for m in models:
            if fam and str(m.get("family") or "").lower() != fam:
                continue
            tags = [str(t).lower() for t in (m.get("tags") or [])]
            if scenario:
                if scenario == "strong" and m.get("tier") != "S":
                    continue
                elif scenario != "strong" and scenario not in tags:
                    continue
            if search:
                hay = f"{pl.get('name','')} {pl.get('providerId','')} {m.get('id','')} {m.get('humanName','')} {m.get('familyLabel','')} {m.get('tagline','')}".lower()
                if search not in hay:
                    continue
            matches.append({
                "callModel": m.get("callModel"),
                "tier": m.get("tier"),
                "family": m.get("family"),
                "familyLabel": m.get("familyLabel"),
                "humanName": m.get("humanName") or m.get("id"),
                "tags": m.get("tags") or [],
                "tagline": m.get("tagline") or "",
                "providerId": pl.get("providerId"),
                "providerName": pl.get("name"),
                "cnDirect": bool(pl.get("cnDirect")),
                "isKeyless": bool(pl.get("isKeyless")),
                "healthy": bool(pl.get("healthy")),
                "remainingToday": pl.get("remainingToday"),
                "dailyLimit": pl.get("dailyLimit"),
                "rpmLimit": pl.get("rpmLimit"),
                "isDefault": bool(m.get("isDefault")),
            })

    return {
        "ok": True,
        "minModelQualityTier": cat.get("minModelQualityTier"),
        "summary": cat.get("summary"),
        "matchedCount": len(matches),
        "models": matches,
        "virtualRoutes": [
            "auto:free",
            "auto:strong",
            "auto:cn-free",
            "auto:global-free",
            "auto:agent",
            "auto:daily-free",
            "auto:coding-free",
        ],
    }


def handle_tool_call(name: str, args: dict[str, Any] | None = None, *, api_url: str = DEFAULT_API_URL, in_process: bool = False) -> dict[str, Any]:
    """Execute one MCP tool call either in-process (from serve.py) or over local HTTP (from stdio)."""
    params = args if isinstance(args, dict) else {}
    base = api_url.rstrip("/")

    if name == "tokenspring_status":
        if in_process:
            import gateway_engine
            import pool_store

            settings = pool_store.load_settings()
            return {
                "ok": True,
                "service": "tokenspring",
                "displayName": "算力泉 · TokenSpring",
                "gitRepo": GIT_REPO_URL,
                "publicShowcaseUrl": PUBLIC_SHOWCASE_URL,
                "summary": pool_store.compute_pool_summary(),
                "minModelQualityTier": settings.get("minModelQualityTier", "A"),
                "endpoints": {
                    "webUi": f"{base}/",
                    "modelShowcaseUi": f"{base}/#models",
                    "openaiBaseUrl": f"{base}/v1",
                    "anthropicMessages": f"{base}/v1/messages",
                    "mcpHttp": f"{base}/mcp",
                    "mcpTools": f"{base}/api/mcp/tools",
                    "modelCatalogJson": f"{base}/api/models/catalog",
                    "modelCatalogMarkdown": f"{base}/api/models/catalog?format=md",
                    "qualityAudit": f"{base}/api/quality/audit",
                    "discoveryStatus": f"{base}/api/discovery/status",
                    "llmsTxt": f"{base}/llms.txt",
                    "agentManifest": f"{base}/api/agent/manifest",
                },
                "virtualRoutes": [m["id"] for m in gateway_engine.VIRTUAL_MODELS],
            }
        health = _http_json("GET", f"{base}/health")
        manifest = _http_json("GET", f"{base}/api/agent/manifest")
        return {
            "ok": True,
            "gitRepo": GIT_REPO_URL,
            "publicShowcaseUrl": PUBLIC_SHOWCASE_URL,
            "health": health,
            "endpoints": manifest.get("endpoints") or {},
            "mcp": manifest.get("mcp") or {},
        }

    if name == "tokenspring_list_models":
        fmt = str(params.get("format") or "json").strip().lower()
        if fmt == "markdown":
            if in_process:
                import pool_store
                cat = pool_store.build_free_model_catalog(include_markdown=True)
                return {"ok": True, "format": "markdown", "markdown": cat.get("markdown", ""), "summary": cat.get("summary")}
            md = _http_text(f"{base}/api/models/catalog?format=md")
            return {"ok": True, "format": "markdown", "markdown": md}
        if in_process:
            import pool_store
            cat = pool_store.build_free_model_catalog(include_markdown=False)
        else:
            cat = _http_json("GET", f"{base}/api/models/catalog")
        return _filter_catalog(cat, params)

    if name == "tokenspring_chat":
        prompt = str(params.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("prompt 不能为空")
        messages: list[dict[str, str]] = []
        sys_prompt = str(params.get("system") or "").strip()
        if sys_prompt:
            messages.append({"role": "system", "content": sys_prompt})
        messages.append({"role": "user", "content": prompt})
        req_body: dict[str, Any] = {
            "model": str(params.get("model") or "auto:free").strip() or "auto:free",
            "messages": messages,
            "temperature": float(params.get("temperature") if params.get("temperature") is not None else 0.4),
            "max_tokens": int(params.get("maxTokens") or 1024),
        }
        if in_process:
            import gateway_engine
            status_code, resp_json, route_headers = gateway_engine.route_chat_completion(req_body)
            if status_code >= 400:
                err_msg = (resp_json.get("error") or {}).get("message") if isinstance(resp_json, dict) else str(resp_json)
                raise RuntimeError(f"HTTP {status_code}: {err_msg}")
            msg = ((resp_json.get("choices") or [{}])[0].get("message") or {})
            content = str(msg.get("content") or "").strip() or str(msg.get("reasoning_content") or "").strip()
            return {
                "ok": True,
                "model": resp_json.get("model") or req_body["model"],
                "provider": route_headers.get("X-TokenSpring-Provider", ""),
                "latencyMs": route_headers.get("X-TokenSpring-Latency-Ms", ""),
                "reply": content,
                "usage": resp_json.get("usage") or {},
            }
        resp = _http_json("POST", f"{base}/v1/chat/completions", req_body, timeout=60.0)
        msg = ((resp.get("choices") or [{}])[0].get("message") or {})
        content = str(msg.get("content") or "").strip() or str(msg.get("reasoning_content") or "").strip()
        return {
            "ok": True,
            "model": resp.get("model") or req_body["model"],
            "reply": content,
            "usage": resp.get("usage") or {},
        }

    if name == "tokenspring_quality_audit":
        if in_process:
            import model_quality
            import pool_store

            settings = pool_store.load_settings()
            min_t = str(settings.get("minModelQualityTier") or "A").upper()
            accs = [a for a in pool_store.list_accounts_ui() if a.get("enabled")]
            return {
                "ok": True,
                "minModelQualityTier": min_t,
                "blockedModelPatterns": settings.get("blockedModelPatterns") or [],
                "accountCount": len(accs),
                "accounts": [
                    {
                        "providerId": a["providerId"],
                        "defaultModel": a["defaultModel"],
                        "qualityTier": a.get("qualityTier"),
                        "inPool": bool(a.get("inPool")),
                        "activeCount": sum(
                            1 for m in (a.get("modelsWithQuality") or [])
                            if not m.get("blocked") and model_quality.TIER_RANK.get(m.get("tier", "B"), 0) >= model_quality.TIER_RANK.get(min_t, 3)
                        ),
                    }
                    for a in accs
                ],
            }
        return _http_json("GET", f"{base}/api/quality/audit")

    if name == "tokenspring_discover":
        run_now = bool(params.get("runNow"))
        if in_process:
            import discovery_engine
            return discovery_engine.run_discovery_cycle(probe_models=True) if run_now else discovery_engine.get_discovery_status()
        if run_now:
            return _http_json("POST", f"{base}/api/discovery/run", {"probeModels": True}, timeout=90.0)
        return _http_json("GET", f"{base}/api/discovery/status")

    if name == "tokenspring_retired_providers":
        if in_process:
            import pool_store
            return {
                "ok": True,
                "count": len(pool_store.RETIRED_FREE_PROVIDER_REASONS),
                "retiredProviders": [
                    {
                        "providerId": pid,
                        "name": str((pool_store.PRESET_BY_ID.get(pid) or {}).get("name") or pid),
                        "reason": reason,
                    }
                    for pid, reason in pool_store.RETIRED_FREE_PROVIDER_REASONS.items()
                ],
            }
        cat = _http_json("GET", f"{base}/api/models/catalog")
        ret = cat.get("retiredProviders") or []
        return {"ok": True, "count": len(ret), "retiredProviders": ret}

    raise ValueError(f"未知工具: {name}")


def handle_jsonrpc_message(
    msg: dict[str, Any],
    *,
    api_url: str = DEFAULT_API_URL,
    in_process: bool = False,
) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 request (shared by both stdio and HTTP /mcp)."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    # JSON-RPC notifications (no id) require no reply
    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2024-11-05")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "tokenspring-mcp",
                    "version": "1.2.0",
                    "homepage": PUBLIC_SHOWCASE_URL,
                    "repository": GIT_REPO_URL,
                },
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        t_name = str(params.get("name") or "")
        t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            out = handle_tool_call(t_name, t_args, api_url=api_url, in_process=in_process)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _write_msg(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve_stdio(*, api_url: str = DEFAULT_API_URL) -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception as exc:
            sys.stderr.write(f"[tokenspring-mcp] invalid json: {exc}\n")
            sys.stderr.flush()
            continue
        resp = handle_jsonrpc_message(msg, api_url=api_url, in_process=False)
        if resp is not None:
            _write_msg(resp)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="TokenSpring zero-dependency stdio MCP server")
    ap.add_argument("--api-url", default=DEFAULT_API_URL, help="TokenSpring gateway URL (default http://127.0.0.1:8789)")
    args = ap.parse_args()
    return serve_stdio(api_url=args.api_url)


if __name__ == "__main__":
    raise SystemExit(main())

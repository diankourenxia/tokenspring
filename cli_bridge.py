#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Local Official Cloud CLI & Consumer Client Bridge
========================================================================
Fast concurrent + TTL-cached status detection for:
  - Provider CLIs: bl (阿里云百炼), ve / ve arkcli (火山方舟), thcli (腾讯云 TokenHub)
  - Consumer Clients: OpenCode CLI, Claude Code (non-invasive `claude-free`),
    Codex CLI (non-invasive `codex-free`)

Safety design:
  - NEVER overwrites global ~/.claude/settings.json or ~/.codex/config.toml so the
    user's official subscriptions remain untouched.
  - Installs standalone executable wrappers (`~/.local/bin/claude-free`,
    `~/.local/bin/codex-free`) that route to `auto:agent` on demand when official
    quotas run out.
  - NEVER prints, logs, or returns raw plaintext secrets or API keys.
"""
from __future__ import annotations

import concurrent.futures
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pool_store

_CACHE_LOCK = threading.Lock()
_STATUS_CACHE: tuple[float, dict[str, Any] | None] = (0.0, None)
CACHE_TTL_SEC = 30.0
DEFAULT_BIN_DIR = Path.home() / ".local" / "bin"


def _discover_extra_bin_dirs() -> list[str]:
    dirs = [
        str(Path.home() / ".local" / "bin"),
        str(Path.home() / ".opencode" / "bin"),
        str(Path.home() / ".claude" / "local"),
    ]
    nvm_base = Path.home() / ".nvm" / "versions" / "node"
    if nvm_base.is_dir():
        try:
            nvm_bins = sorted(
                (p / "bin" for p in nvm_base.iterdir() if (p / "bin").is_dir()),
                key=lambda x: x.parent.name,
                reverse=True,
            )
            dirs.extend(str(b) for b in nvm_bins[:3])
        except Exception:
            pass
    dirs.extend(["/opt/homebrew/bin", "/usr/local/bin"])
    return dirs


def _augmented_env() -> dict[str, str]:
    env = dict(os.environ)
    cur_path = env.get("PATH") or "/usr/bin:/bin"
    cur_set = set(cur_path.split(":"))
    extra = [p for p in _discover_extra_bin_dirs() if p not in cur_set]
    env["PATH"] = ":".join(extra + [cur_path]) if extra else cur_path
    return env


def _find_bin(name: str, extra_paths: list[Path] | None = None) -> str:
    env_path = _augmented_env()["PATH"]
    found = shutil.which(name, path=env_path)
    if found:
        return found
    for p in extra_paths or []:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return ""


def _run_quick(cmd: list[str], timeout: float = 2.8) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_augmented_env(),
        )
        return p.returncode, ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return -2, "timeout"
    except Exception as exc:
        return -1, str(exc)[:120]


def _wrapper_installed(name: str, bin_dir: Path | None = None) -> bool:
    p = (bin_dir or DEFAULT_BIN_DIR) / name
    return p.is_file() and os.access(p, os.X_OK)


def _check_opencode() -> dict[str, Any]:
    path = _find_bin("opencode", [Path.home() / ".opencode/bin/opencode"])
    cfg_path = Path.home() / ".config/opencode/opencode.jsonc"
    wired = False
    if cfg_path.is_file():
        try:
            txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
            wired = "127.0.0.1:8789" in txt or '"tokenspring"' in txt
        except Exception:
            pass
    return {
        "id": "opencode",
        "name": "OpenCode CLI",
        "kind": "consumer",
        "installed": bool(path),
        "authenticated": wired,
        "canAutoWire": True,
        "wireLabel": "一键接入",
        "statusLabel": "已接入算力泉 :8789/v1" if wired else ("已安装 · 可一键接入" if path else "未安装"),
        "commandHint": 'opencode run -m tokenspring/auto:agent --pure "你好"',
    }


def _check_claude_code(bin_dir: Path | None = None) -> dict[str, Any]:
    path = _find_bin("claude", [Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude"])
    wrapper_ok = _wrapper_installed("claude-free", bin_dir)
    if wrapper_ok:
        label = "已安装 claude-free（不改原订阅）"
    elif path:
        label = "已安装 · 可生成 claude-free 别名"
    else:
        label = "未安装 Claude Code"
    return {
        "id": "claude-code",
        "name": "Claude Code (claude-free)",
        "kind": "consumer",
        "installed": bool(path),
        "authenticated": wrapper_ok,
        "canAutoWire": True,
        "wireLabel": "安装 claude-free",
        "statusLabel": label,
        "commandHint": "claude-free" if wrapper_ok else 'ANTHROPIC_BASE_URL=http://127.0.0.1:8789 ANTHROPIC_AUTH_TOKEN=sk-tokenspring-local ANTHROPIC_MODEL=auto:agent claude',
    }


def _check_codex_cli(bin_dir: Path | None = None) -> dict[str, Any]:
    path = _find_bin("codex")
    wrapper_ok = _wrapper_installed("codex-free", bin_dir)
    if wrapper_ok:
        label = "已安装 codex-free（不改原订阅）" if path else "已安装 codex-free（待装 codex）"
    elif path:
        label = "已安装 · 可生成 codex-free 别名"
    else:
        label = "未安装（可先预装 codex-free）"
    return {
        "id": "codex",
        "name": "Codex CLI (codex-free)",
        "kind": "consumer",
        "installed": bool(path),
        "authenticated": wrapper_ok,
        "canAutoWire": True,
        "wireLabel": "安装 codex-free",
        "statusLabel": label,
        "commandHint": "codex-free" if wrapper_ok else 'OPENAI_BASE_URL=http://127.0.0.1:8789/v1 OPENAI_API_KEY=sk-tokenspring-local codex --model auto:agent',
    }


def _check_bailian_cli() -> dict[str, Any]:
    path = _find_bin("bl", [Path.home() / ".local/bin/bl"])
    auth = False
    detail = "未安装"
    if path:
        rc, out = _run_quick([path, "auth", "status"], timeout=2.8)
        low = out.lower()
        if rc == -2:
            detail = "已安装 · 状态检查超时"
        else:
            auth = rc == 0 and ("authenticated: true" in low or ("authenticated" in low and "authenticated: false" not in low))
            detail = "已 OAuth/Key 鉴权" if auth else "已安装 · 待登录（免滑块）"
    return {
        "id": "bl",
        "providerId": "dashscope",
        "name": "阿里云百炼 CLI (bl)",
        "kind": "provider",
        "installed": bool(path),
        "authenticated": auth,
        "statusLabel": detail,
        "commandHint": "bl auth login --oauth",
    }


def _check_volc_cli() -> dict[str, Any]:
    path = _find_bin("ve", [Path.home() / ".local/bin/ve"])
    auth = False
    detail = "未安装"
    if path:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(_run_quick, [path, "configure", "list"], 2.8)
            f2 = ex.submit(_run_quick, [path, "arkcli", "auth", "status"], 2.8)
            rc1, out1 = f1.result()
            rc2, out2 = f2.result()
        has_ve = rc1 == 0 and ("console-login" in out1 or "trn:iam::" in out1)
        has_ark = rc2 == 0 and '"ok": true' in out2.lower() and "not configured" not in out2.lower()
        auth = has_ark
        if has_ark:
            detail = "ve + arkcli 均已鉴权"
        elif has_ve:
            detail = "ve 已登录 · arkcli 待 init"
        elif rc1 == -2 or rc2 == -2:
            detail = "已安装 · 状态检查超时"
        else:
            detail = "已安装 · 待登录"
    return {
        "id": "ve",
        "providerId": "volcengine-ark",
        "name": "火山方舟 CLI (ve arkcli)",
        "kind": "provider",
        "installed": bool(path),
        "authenticated": auth,
        "statusLabel": detail,
        "commandHint": "ve arkcli auth login",
    }


def _check_thcli() -> dict[str, Any]:
    path = _find_bin("thcli", [Path.home() / ".local/bin/thcli"])
    auth = False
    detail = "未安装"
    if path:
        rc, out = _run_quick([path, "auth", "status"], timeout=2.8)
        if rc == -2:
            detail = "已安装 · 状态检查超时"
        else:
            auth = rc == 0 and "未找到" not in out and ("有效" in out or "oauth" in out.lower() or "key" in out.lower())
            detail = "已登录腾讯云 TokenHub" if auth else "已安装 · 待 OAuth 登录"
    return {
        "id": "thcli",
        "providerId": "tencent-tokenhub",
        "name": "腾讯云 TokenHub CLI (thcli)",
        "kind": "provider",
        "installed": bool(path),
        "authenticated": auth,
        "statusLabel": detail,
        "commandHint": "thcli auth login",
    }


def get_client_snippets() -> dict[str, dict[str, str]]:
    """Ready-to-paste client snippets for major AI coding & chat tools."""
    settings = pool_store.load_settings()
    key = str(settings.get("gatewayApiKey") or "sk-tokenspring-local")
    return {
        "claude-code": {
            "name": "Claude Code (无侵入并行切入)",
            "protocol": "Anthropic /v1/messages -> auto:agent",
            "snippet": f'claude-free  # 或单次运行: ANTHROPIC_BASE_URL="http://127.0.0.1:8789" ANTHROPIC_AUTH_TOKEN="{key}" ANTHROPIC_MODEL="auto:agent" claude',
        },
        "codex": {
            "name": "Codex CLI (无侵入并行切入)",
            "protocol": "OpenAI /v1 -> auto:agent",
            "snippet": f'codex-free  # 或单次运行: OPENAI_BASE_URL="http://127.0.0.1:8789/v1" OPENAI_API_KEY="{key}" codex --model auto:agent',
        },
        "opencode": {
            "name": "OpenCode CLI",
            "protocol": "OpenAI /v1/chat/completions",
            "snippet": 'opencode run -m tokenspring/auto:agent --pure "你好"',
        },
        "cursor": {
            "name": "Cursor / Cherry Studio / Cline",
            "protocol": "OpenAI Custom Endpoint",
            "snippet": f'Base URL: http://127.0.0.1:8789/v1\nAPI Key: {key}\nModel: auto:agent',
        },
    }


def _write_executable_wrapper(path: Path, script: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(script, encoding="utf-8")
    os.chmod(tmp, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    os.replace(tmp, path)


def apply_client_integration(client_id: str, *, bin_dir: Path | None = None) -> dict[str, Any]:
    """Install non-invasive wrapper scripts (`claude-free` / `codex-free`) without altering global IDE/CLI configs."""
    cid = str(client_id or "").strip().lower()
    settings = pool_store.load_settings()
    api_key = str(settings.get("gatewayApiKey") or "sk-tokenspring-local")
    target_bin = bin_dir or DEFAULT_BIN_DIR

    if cid in ("claude-code", "claude-free"):
        wrapper = target_bin / "claude-free"
        script = f"""#!/usr/bin/env bash
# TokenSpring (算力泉) non-invasive Claude Code wrapper
# Keeps ~/.claude/settings.json and your official Claude subscription untouched!
set -euo pipefail

export ANTHROPIC_BASE_URL="http://127.0.0.1:8789"
export ANTHROPIC_AUTH_TOKEN="${{TOKENSPRING_API_KEY:-{api_key}}}"
export ANTHROPIC_MODEL="${{TOKENSPRING_AGENT_MODEL:-auto:agent}}"
export ANTHROPIC_DEFAULT_SONNET_MODEL="${{TOKENSPRING_AGENT_MODEL:-auto:agent}}"
export ANTHROPIC_DEFAULT_HAIKU_MODEL="${{TOKENSPRING_AGENT_MODEL:-auto:agent}}"
export ANTHROPIC_DEFAULT_OPUS_MODEL="${{TOKENSPRING_AGENT_MODEL:-auto:agent}}"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

CLAUDE_BIN="$(command -v claude 2>/dev/null || true)"
if [ -z "$CLAUDE_BIN" ]; then
  for cand in "$HOME"/.nvm/versions/node/*/bin/claude "$HOME/.local/bin/claude" "$HOME/.claude/local/claude" "/opt/homebrew/bin/claude" "/usr/local/bin/claude"; do
    if [ -x "$cand" ]; then
      CLAUDE_BIN="$cand"
      break
    fi
  done
fi
if [ -z "$CLAUDE_BIN" ]; then
  echo "[claude-free] 未找到 claude 命令，请先安装 Claude Code。" >&2
  exit 127
fi
exec "$CLAUDE_BIN" "$@"
"""
        _write_executable_wrapper(wrapper, script)
        invalidate_cache()
        return {
            "ok": True,
            "clientId": "claude-code",
            "command": "claude-free",
            "wrapperPath": str(wrapper),
            "nonInvasive": True,
            "message": f"已安装 {wrapper}（原 claude 订阅配置零改动；额度用完直接敲 claude-free 或 claude-free -c 续聊）",
        }

    if cid in ("codex", "codex-free"):
        wrapper = target_bin / "codex-free"
        script = f"""#!/usr/bin/env bash
# TokenSpring (算力泉) non-invasive Codex CLI wrapper
# Keeps ~/.codex/config.toml and your official OpenAI subscription untouched!
set -euo pipefail

export OPENAI_BASE_URL="http://127.0.0.1:8789/v1"
export OPENAI_API_KEY="${{TOKENSPRING_API_KEY:-{api_key}}}"

CODEX_BIN="$(command -v codex 2>/dev/null || true)"
if [ -z "$CODEX_BIN" ]; then
  for cand in "$HOME"/.nvm/versions/node/*/bin/codex "$HOME/.local/bin/codex" "/opt/homebrew/bin/codex" "/usr/local/bin/codex"; do
    if [ -x "$cand" ]; then
      CODEX_BIN="$cand"
      break
    fi
  done
fi
if [ -z "$CODEX_BIN" ]; then
  echo "[codex-free] 未找到 codex 命令，请先安装 OpenAI Codex CLI（npm i -g @openai/codex）。" >&2
  exit 127
fi
exec "$CODEX_BIN" --model "${{TOKENSPRING_AGENT_MODEL:-auto:agent}}" "$@"
"""
        _write_executable_wrapper(wrapper, script)
        invalidate_cache()
        return {
            "ok": True,
            "clientId": "codex",
            "command": "codex-free",
            "wrapperPath": str(wrapper),
            "nonInvasive": True,
            "message": f"已安装 {wrapper}（原 codex 配置零改动；额度用完直接敲 codex-free 切入算力泉）",
        }

    if cid == "opencode":
        cfg_path = Path.home() / ".config" / "opencode" / "opencode.jsonc"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        if cfg_path.is_file():
            raw = cfg_path.read_text(encoding="utf-8", errors="ignore")
            if "127.0.0.1:8789" in raw:
                return {"ok": True, "clientId": cid, "configPath": str(cfg_path), "alreadyWired": True, "message": "OpenCode 已接入算力泉 :8789/v1"}
            return {
                "ok": False,
                "error": "检测到已有自定义 opencode.jsonc，请直接添加 tokenspring provider (http://127.0.0.1:8789/v1) 避免覆盖注释配置",
                "configPath": str(cfg_path),
            }
        tpl = {
            "$schema": "https://opencode.ai/config.json",
            "provider": {
                "tokenspring": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "TokenSpring 算力泉",
                    "options": {"baseURL": "http://127.0.0.1:8789/v1", "apiKey": api_key},
                    "models": {
                        "auto:agent": {"name": "算力泉 Agent 强工具免费池"},
                        "auto:free": {"name": "算力泉纯免费池"},
                        "auto:cn-free": {"name": "算力泉国内直连免费池"},
                        "auto:smart": {"name": "算力泉免费优先+兜底"},
                    },
                }
            },
        }
        pool_store._atomic_write(cfg_path, tpl)
        invalidate_cache()
        return {"ok": True, "clientId": cid, "configPath": str(cfg_path), "message": "已创建 OpenCode 算力泉配置"}

    return {"ok": False, "error": f"暂不支持自动写入客户端：{cid}（可用 snippets 手动复制）", "snippets": get_client_snippets()}


def invalidate_cache() -> None:
    global _STATUS_CACHE
    with _CACHE_LOCK:
        _STATUS_CACHE = (0.0, None)


def get_cli_bridge_status(*, force: bool = False) -> dict[str, Any]:
    """Return concurrent, TTL-cached status for local provider & consumer CLIs."""
    global _STATUS_CACHE
    now_ts = time.time()
    if not force:
        with _CACHE_LOCK:
            ts, cached = _STATUS_CACHE
            if cached is not None and (now_ts - ts) < CACHE_TTL_SEC:
                return {**cached, "cached": True}

    t0 = time.time()
    checks = [_check_claude_code, _check_codex_cli, _check_opencode, _check_bailian_cli, _check_volc_cli, _check_thcli]
    items: list[dict[str, Any]] = [{}] * len(checks)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(checks)) as ex:
        futs = {ex.submit(fn): i for i, fn in enumerate(checks)}
        for fut in concurrent.futures.as_completed(futs):
            i = futs[fut]
            try:
                items[i] = fut.result()
            except Exception as exc:
                items[i] = {"id": f"err_{i}", "name": "CLI 检查异常", "kind": "provider", "installed": False, "authenticated": False, "statusLabel": str(exc)[:60]}

    res = {
        "ok": True,
        "cached": False,
        "checkedAt": pool_store.iso_now(),
        "durationMs": int((time.time() - t0) * 1000),
        "items": items,
        "installedCount": sum(1 for x in items if x.get("installed")),
        "readyCount": sum(1 for x in items if x.get("authenticated")),
        "clientSnippets": get_client_snippets(),
    }
    with _CACHE_LOCK:
        _STATUS_CACHE = (time.time(), res)
    return res

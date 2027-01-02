#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Local AI Agent / Editor / CLI Free Quota Manager
=======================================================================
Detects installed local AI Agents, Coding IDEs, and CLIs (read-only path/binary
checks — zero scraping, zero auth bypass, zero plaintext secret exposure) and
tracks their official free-tier Token & Call quotas in `data/agent-quotas.json`.

Deduplication guarantee:
  - If an Agent's underlying API channel (e.g. `opencode-zen`, `kilo-code`) is
    ALREADY enabled & healthy inside `data/pool.json`, that item is flagged
    `dedupInApiPool=True` and excluded from `agentPoolTokens` so the combined
    Hero total NEVER double-counts the same quota.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pool_store

_LOCK = threading.RLock()
_DETECT_CACHE: tuple[float, dict[str, bool]] = (0.0, {})
_DETECT_TTL_SEC = 60.0

AGENT_QUOTAS_FILENAME = "agent-quotas.json"


def _store_path() -> Path:
    return pool_store.DATA_DIR / AGENT_QUOTAS_FILENAME


BUILTIN_AGENT_CATALOG: list[dict[str, Any]] = [
    {
        "id": "agent_antigravity",
        "name": "Antigravity IDE",
        "kind": "ide",
        "detectApps": ["Antigravity.app"],
        "detectBins": ["agy"],
        "detectExts": [],
        "linkedApiProvider": "",
        "estTokens": 3_000_000,
        "monthlyCalls": 1500,
        "dailyCalls": 50,
        "period": "monthly",
        "quotaNote": "内置多模型 Agent 免费额（Gemini / Claude 等）",
        "portalUrl": "https://antigravity.google/",
    },
    {
        "id": "agent_qoder",
        "name": "Qoder AI IDE",
        "kind": "ide",
        "detectApps": ["Qoder.app"],
        "detectBins": ["qoder"],
        "detectExts": [],
        "linkedApiProvider": "",
        "estTokens": 2_000_000,
        "monthlyCalls": 2000,
        "dailyCalls": 66,
        "period": "monthly",
        "quotaNote": "官方免费版 1,000 积分 + 2,000 补全/月",
        "portalUrl": "https://qoder.com/",
    },
    {
        "id": "agent_cursor",
        "name": "Cursor Free",
        "kind": "ide",
        "detectApps": ["Cursor.app"],
        "detectBins": ["cursor"],
        "detectExts": [],
        "linkedApiProvider": "",
        "estTokens": 750_000,
        "monthlyCalls": 2050,
        "dailyCalls": 68,
        "period": "monthly",
        "quotaNote": "Hobby 免费层：2,000 补全 + 50 慢速对话/月",
        "portalUrl": "https://cursor.com/pricing",
    },
    {
        "id": "agent_opencode",
        "name": "OpenCode Zen",
        "kind": "cli",
        "detectApps": [],
        "detectBins": ["opencode"],
        "detectExts": [],
        "linkedApiProvider": "opencode-zen",
        "estTokens": 4_500_000,
        "monthlyCalls": 3000,
        "dailyCalls": 100,
        "period": "daily",
        "quotaNote": "终端内置免费模型（Big Pickle / GLM / MiniMax 等）",
        "portalUrl": "https://opencode.ai/",
    },
    {
        "id": "agent_copilot",
        "name": "GitHub Copilot Free",
        "kind": "ext",
        "detectApps": [],
        "detectBins": ["gh"],
        "detectExts": ["github.copilot"],
        "linkedApiProvider": "",
        "estTokens": 750_000,
        "monthlyCalls": 2050,
        "dailyCalls": 68,
        "period": "monthly",
        "quotaNote": "GitHub 账号免费：2,000 补全 + 50 Agent 对话/月",
        "portalUrl": "https://github.com/features/copilot/plans",
    },
    {
        "id": "agent_gemini_cli",
        "name": "Gemini CLI Free",
        "kind": "cli",
        "detectApps": [],
        "detectBins": ["gemini"],
        "detectExts": [],
        "linkedApiProvider": "",
        "estTokens": 10_000_000,
        "monthlyCalls": 30000,
        "dailyCalls": 1000,
        "period": "daily",
        "quotaNote": "Google 个人登录：60 RPM / 1,000 次/日免费 Agent",
        "portalUrl": "https://github.com/google-gemini/gemini-cli",
    },
    {
        "id": "agent_windsurf",
        "name": "Windsurf Free",
        "kind": "ide",
        "detectApps": ["Windsurf.app"],
        "detectBins": ["windsurf"],
        "detectExts": ["codeium"],
        "linkedApiProvider": "",
        "estTokens": 500_000,
        "monthlyCalls": 25,
        "dailyCalls": 1,
        "period": "monthly",
        "quotaNote": "免费版 25 Prompt 积分/月 + 无限 Tab 补全",
        "portalUrl": "https://windsurf.com/pricing",
    },
    {
        "id": "agent_trae",
        "name": "Trae Free",
        "kind": "ide",
        "detectApps": ["Trae.app"],
        "detectBins": ["trae"],
        "detectExts": [],
        "linkedApiProvider": "",
        "estTokens": 1_500_000,
        "monthlyCalls": 300,
        "dailyCalls": 10,
        "period": "monthly",
        "quotaNote": "字节 Trae 官方免费模型与月度体验额度",
        "portalUrl": "https://www.trae.ai/",
    },
    {
        "id": "agent_kiro",
        "name": "AWS Kiro Free",
        "kind": "ide",
        "detectApps": ["Kiro.app"],
        "detectBins": ["kiro"],
        "detectExts": [],
        "linkedApiProvider": "",
        "estTokens": 750_000,
        "monthlyCalls": 50,
        "dailyCalls": 2,
        "period": "monthly",
        "quotaNote": "免费层每月 50 Vibe/Spec 积分",
        "portalUrl": "https://kiro.dev/pricing/",
    },
    {
        "id": "agent_cline",
        "name": "Cline / Roo 免费模型",
        "kind": "ext",
        "detectApps": [],
        "detectBins": ["cline"],
        "detectExts": ["cline", "rooveterinaryinc"],
        "linkedApiProvider": "",
        "estTokens": 1_000_000,
        "monthlyCalls": 200,
        "dailyCalls": 10,
        "period": "monthly",
        "quotaNote": "插件内置限时免费 Stealth 与开源模型",
        "portalUrl": "https://cline.bot/",
    },
]

_BUILTIN_BY_ID = {x["id"]: x for x in BUILTIN_AGENT_CATALOG}


def _scan_installed_map(force: bool = False) -> dict[str, bool]:
    """Fast cached read-only detection of local AI Agents / IDEs / CLIs."""
    global _DETECT_CACHE
    now = time.time()
    if not force and _DETECT_CACHE[1] and (now - _DETECT_CACHE[0]) < _DETECT_TTL_SEC:
        return dict(_DETECT_CACHE[1])

    extra_dirs = [
        str(Path.home() / ".local" / "bin"),
        str(Path.home() / ".opencode" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    search_path = ":".join(extra_dirs + [os.environ.get("PATH") or "/usr/bin:/bin"])

    ext_names: set[str] = set()
    for ext_root in (
        Path.home() / ".vscode/extensions",
        Path.home() / ".cursor/extensions",
        Path.home() / ".windsurf/extensions",
        Path.home() / ".antigravity/extensions",
        Path.home() / ".trae/extensions",
        Path.home() / ".kiro/extensions",
    ):
        if ext_root.is_dir():
            try:
                for child in ext_root.iterdir():
                    ext_names.add(child.name.lower())
            except Exception:
                pass

    apps_dir = Path("/Applications")
    user_apps_dir = Path.home() / "Applications"
    out: dict[str, bool] = {}
    for spec in BUILTIN_AGENT_CATALOG:
        found = False
        for app in spec.get("detectApps") or []:
            if (apps_dir / app).exists() or (user_apps_dir / app).exists():
                found = True
                break
        if not found:
            for b in spec.get("detectBins") or []:
                if shutil.which(b, path=search_path):
                    found = True
                    break
        if not found:
            for kw in spec.get("detectExts") or []:
                if any(kw in en for en in ext_names):
                    found = True
                    break
        out[spec["id"]] = found

    _DETECT_CACHE = (now, dict(out))
    return out


def _load_doc() -> dict[str, Any]:
    p = _store_path()
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("overrides", {})
                d.setdefault("custom", [])
                return d
        except Exception:
            pass
    return {"schemaVersion": 1, "overrides": {}, "custom": []}


def _save_doc(doc: dict[str, Any]) -> None:
    pool_store._atomic_write(_store_path(), doc)


def _live_api_provider_ids() -> set[str]:
    """Return providerIds currently healthy/live in API pool to prevent double-counting."""
    try:
        accs = pool_store.list_accounts_ui()
        return {str(a.get("providerId") or "") for a in accs if pool_store._is_account_live_free(a)}
    except Exception:
        return set()


def list_agent_quotas(*, force_detect: bool = False) -> dict[str, Any]:
    """Return merged built-in detected + custom/sniffed Agent free quotas and transparent totals."""
    with _LOCK:
        doc = _load_doc()
        overrides: dict[str, Any] = doc.get("overrides") or {}
        custom_items: list[dict[str, Any]] = list(doc.get("custom") or [])

    installed_map = _scan_installed_map(force=force_detect)
    live_api_pids = _live_api_provider_ids()
    items: list[dict[str, Any]] = []

    for spec in BUILTIN_AGENT_CATALOG:
        aid = spec["id"]
        ov = overrides.get(aid) if isinstance(overrides.get(aid), dict) else {}
        installed = bool(installed_map.get(aid))
        # Default enabled if installed locally unless user explicitly disabled it
        enabled = bool(ov["enabled"]) if "enabled" in ov else installed
        est_tokens = max(0, int(ov.get("estTokens", spec["estTokens"])))
        monthly_calls = max(0, int(ov.get("monthlyCalls", spec["monthlyCalls"])))
        daily_calls = max(0, int(ov.get("dailyCalls", spec["dailyCalls"])))
        linked_pid = str(spec.get("linkedApiProvider") or "")
        dedup_in_api = bool(linked_pid and linked_pid in live_api_pids)
        counted = bool(enabled and not dedup_in_api)

        items.append({
            "id": aid,
            "name": str(ov.get("name") or spec["name"]),
            "kind": str(spec["kind"]),
            "source": "builtin",
            "installed": installed,
            "enabled": enabled,
            "dedupInApiPool": dedup_in_api,
            "linkedApiProvider": linked_pid,
            "counted": counted,
            "estTokens": est_tokens,
            "estTokensLabel": f"≈ {pool_store.format_tokens_zh(est_tokens)} Tok" if est_tokens > 0 else "0 Tok",
            "monthlyCalls": monthly_calls,
            "dailyCalls": daily_calls,
            "period": str(ov.get("period") or spec["period"]),
            "quotaNote": str(ov.get("quotaNote") or spec["quotaNote"]),
            "portalUrl": str(ov.get("portalUrl") or spec["portalUrl"]),
        })

    for raw in custom_items:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        enabled = bool(raw.get("enabled", True))
        est_tokens = max(0, int(raw.get("estTokens") or 0))
        monthly_calls = max(0, int(raw.get("monthlyCalls") or 0))
        daily_calls = max(0, int(raw.get("dailyCalls") or 0))
        items.append({
            "id": str(raw["id"]),
            "name": str(raw.get("name") or "自定义 Agent"),
            "kind": str(raw.get("kind") or "agent"),
            "source": str(raw.get("source") or "custom"),
            "installed": True,
            "enabled": enabled,
            "dedupInApiPool": False,
            "linkedApiProvider": "",
            "counted": enabled,
            "estTokens": est_tokens,
            "estTokensLabel": f"≈ {pool_store.format_tokens_zh(est_tokens)} Tok" if est_tokens > 0 else "0 Tok",
            "monthlyCalls": monthly_calls,
            "dailyCalls": daily_calls,
            "period": str(raw.get("period") or "monthly"),
            "quotaNote": str(raw.get("quotaNote") or ""),
            "portalUrl": str(raw.get("portalUrl") or ""),
        })

    # Sort: counted/enabled first, then installed, then estTokens desc
    items.sort(key=lambda x: (0 if x["counted"] else (1 if x["installed"] else 2), -x["estTokens"], x["name"].lower()))

    counted_items = [x for x in items if x["counted"]]
    total_tokens = sum(int(x["estTokens"]) for x in counted_items)
    total_monthly_calls = sum(int(x["monthlyCalls"]) for x in counted_items)
    total_daily_calls = sum(int(x["dailyCalls"]) for x in counted_items)
    installed_cnt = sum(1 for x in items if x["installed"])

    return {
        "ok": True,
        "summary": {
            "installedCount": installed_cnt,
            "enabledCount": len(counted_items),
            "totalItems": len(items),
            "agentPoolTokens": total_tokens,
            "agentPoolTokensLabel": f"≈ {pool_store.format_tokens_zh(total_tokens)} Tok" if total_tokens > 0 else "0 Tok",
            "agentPoolShortLabel": pool_store.format_tokens_zh(total_tokens) if total_tokens > 0 else "0",
            "agentMonthlyCalls": total_monthly_calls,
            "agentDailyCalls": total_daily_calls,
        },
        "items": items,
    }


def get_agent_pool_summary() -> dict[str, Any]:
    """Fast summary helper called by pool_store.compute_pool_summary()."""
    return list_agent_quotas(force_detect=False)["summary"]


def upsert_agent_quota(payload: dict[str, Any]) -> dict[str, Any]:
    """Toggle, edit, or create an Agent/Editor free quota item."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid payload")
    aid = str(payload.get("id") or "").strip()

    with _LOCK:
        doc = _load_doc()
        overrides = doc.setdefault("overrides", {})
        custom = doc.setdefault("custom", [])

        if aid and aid in _BUILTIN_BY_ID:
            cur = dict(overrides.get(aid) or {})
            if "enabled" in payload:
                cur["enabled"] = bool(payload["enabled"])
            if "estTokens" in payload and payload["estTokens"] is not None:
                cur["estTokens"] = max(0, int(payload["estTokens"]))
            if "monthlyCalls" in payload and payload["monthlyCalls"] is not None:
                cur["monthlyCalls"] = max(0, int(payload["monthlyCalls"]))
            if "dailyCalls" in payload and payload["dailyCalls"] is not None:
                cur["dailyCalls"] = max(0, int(payload["dailyCalls"]))
            if "quotaNote" in payload:
                cur["quotaNote"] = str(payload["quotaNote"] or "")[:160]
            if "period" in payload and payload["period"] in ("daily", "monthly", "grant"):
                cur["period"] = str(payload["period"])
            overrides[aid] = cur
            _save_doc(doc)
        else:
            name = str(payload.get("name") or "").strip()[:60]
            if not name and not aid:
                raise ValueError("Agent 名称不能为空")
            if not aid:
                slug = hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:8]
                aid = f"agent_custom_{slug}"
            existing = next((c for c in custom if c.get("id") == aid), None)
            est_tok = payload.get("estTokens")
            note = str(payload.get("quotaNote") or "").strip()[:160]
            if est_tok is None and note:
                est_tok = pool_store.estimate_tokens_from_text(note, category="editor")["estTokens"]
            rec = {
                "id": aid,
                "name": name or (existing.get("name") if existing else "自定义 Agent"),
                "kind": str(payload.get("kind") or (existing.get("kind") if existing else "agent")),
                "source": str(payload.get("source") or (existing.get("source") if existing else "custom")),
                "enabled": bool(payload["enabled"]) if "enabled" in payload else bool(existing.get("enabled", True) if existing else True),
                "estTokens": max(0, int(est_tok if est_tok is not None else (existing.get("estTokens", 500_000) if existing else 500_000))),
                "monthlyCalls": max(0, int(payload.get("monthlyCalls", existing.get("monthlyCalls", 100) if existing else 100))),
                "dailyCalls": max(0, int(payload.get("dailyCalls", existing.get("dailyCalls", 10) if existing else 10))),
                "period": str(payload.get("period") or (existing.get("period") if existing else "monthly")),
                "quotaNote": note or (existing.get("quotaNote") if existing else ""),
                "portalUrl": str(payload.get("portalUrl") or (existing.get("portalUrl") if existing else "")),
            }
            if existing:
                existing.update(rec)
            else:
                custom.append(rec)
            _save_doc(doc)

    return list_agent_quotas(force_detect=False)


def delete_agent_quota(agent_id: str) -> dict[str, Any]:
    aid = str(agent_id or "").strip()
    if not aid:
        raise ValueError("Missing agent id")
    with _LOCK:
        doc = _load_doc()
        if aid in _BUILTIN_BY_ID:
            doc.setdefault("overrides", {})[aid] = {"enabled": False}
        else:
            doc["custom"] = [c for c in (doc.get("custom") or []) if c.get("id") != aid]
        _save_doc(doc)
    return list_agent_quotas(force_detect=False)


def enroll_from_sniffer_event(ev: dict[str, Any]) -> dict[str, Any]:
    """Convert a sniffed editor_quota / agent lead into an active Agent free quota entry."""
    name = str(ev.get("providerName") or ev.get("sourceName") or ev.get("title") or "嗅探 Agent").strip()[:48]
    summary = str(ev.get("summary") or ev.get("title") or "").strip()[:160]
    est_tok = int(ev.get("estTokens") or 0)
    if est_tok <= 0:
        est_tok = pool_store.estimate_tokens_from_text(f"{ev.get('title', '')} {summary}", category="editor")["estTokens"]
    if est_tok <= 0:
        est_tok = 500_000  # conservative default for verified limited-time free editor model
    dedup_key = str(ev.get("dedupKey") or ev.get("id") or name).lower()
    aid = "agent_sniff_" + hashlib.sha1(dedup_key.encode("utf-8")).hexdigest()[:8]
    return upsert_agent_quota({
        "id": aid,
        "name": name,
        "kind": "editor",
        "source": "sniffer",
        "enabled": True,
        "estTokens": est_tok,
        "monthlyCalls": max(50, est_tok // 15_000),
        "dailyCalls": max(5, est_tok // (15_000 * 30)),
        "period": "grant",
        "quotaNote": summary,
        "portalUrl": str(ev.get("url") or ""),
    })

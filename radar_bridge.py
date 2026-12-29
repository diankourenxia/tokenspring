#!/usr/bin/env python3
"""
Bridge between TokenSpring and the 9-source Full-Web Free Quota Radar.
Reuses `projects/automation-hub/free_quota_radar.py` directly (zero code duplication),
enriches items with pool-match metadata, supports background periodic auto-scanning,
and converts newly discovered OpenAI-compatible free providers into drop-in
`providers/custom.d/*.json` plugins in one call.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pool_store

PROJECT_DIR = Path(__file__).resolve().parent
_RADAR_SCAN_LOCK = threading.Lock()
_LAST_AUTO_SCAN_TRY_TS = 0.0


def _resolve_radar_dir() -> Path | None:
    cands = []
    env_dir = (os.environ.get("TOKENSPRING_RADAR_DIR") or "").strip()
    if env_dir:
        cands.append(Path(env_dir).expanduser())
    cands.extend([
        PROJECT_DIR / "radar",
        Path.home() / "Desktop" / "wodeapp" / "projects" / "automation-hub",
    ])
    for d in cands:
        if (d / "free_quota_radar.py").is_file():
            return d
    return None


def _load_radar_module():
    hub_dir = _resolve_radar_dir()
    if not hub_dir:
        return None
    if str(hub_dir) not in sys.path:
        sys.path.insert(0, str(hub_dir))
    import free_quota_radar  # type: ignore
    return free_quota_radar


def get_radar_overview() -> dict[str, Any]:
    mod = _load_radar_module()
    if mod is None:
        return {"ok": True, "providers": [], "note": "Standalone mode (radar module optional)"}
    ov = mod.get_overview(auto_scan_if_missing=False)
    pool_accs = pool_store.list_accounts_ui()
    pool_prov_counts: dict[str, int] = {}
    for a in pool_accs:
        pid = a.get("providerId") or ""
        pool_prov_counts[pid] = pool_prov_counts.get(pid, 0) + 1

    kept_providers: list[dict[str, Any]] = []
    filtered_retired: list[dict[str, Any]] = []
    for p in ov.get("providers") or []:
        pid = str(p.get("id") or "")
        retired_reason = pool_store.get_retired_free_reason(pid)
        if retired_reason:
            filtered_retired.append({
                "id": pid,
                "name": str(p.get("name") or pid),
                "reason": retired_reason,
            })
            continue
        p["cockpitAccountCount"] = pool_prov_counts.get(pid, 0)
        p["hasPreset"] = pid in pool_store.PRESET_BY_ID
        p["canGenerateDraft"] = bool(p.get("baseUrl") and pid and not p["hasPreset"])
        kept_providers.append(p)
    ov["providers"] = kept_providers
    ov["filteredRetiredProviders"] = filtered_retired
    return ov


def trigger_radar_scan(*, use_ai: bool = True) -> dict[str, Any]:
    mod = _load_radar_module()
    if mod is None:
        return {"ok": False, "error": "未配置外部羊毛雷达目录（可设 TOKENSPRING_RADAR_DIR）"}
    with _RADAR_SCAN_LOCK:
        mod.scan_all(use_ai=use_ai)
    return get_radar_overview()


def maybe_auto_scan_radar() -> dict[str, Any]:
    """Run a background radar scan only when radar module exists and last scan is older than `radarAutoScanHours`."""
    global _LAST_AUTO_SCAN_TRY_TS
    now_ts = time.time()
    if (now_ts - _LAST_AUTO_SCAN_TRY_TS) < 1800:
        return {"ok": True, "skipped": True, "reason": "cooldown"}

    mod = _load_radar_module()
    if mod is None:
        return {"ok": True, "skipped": True, "reason": "no_radar_module"}

    settings = pool_store.load_settings()
    max_age_sec = max(3600, int(settings.get("radarAutoScanHours") or 12) * 3600)
    ov = mod.get_overview(auto_scan_if_missing=False)
    scanned_at = str(ov.get("scannedAt") or "").strip()
    last_ts = 0.0
    if scanned_at:
        try:
            last_ts = dt.datetime.fromisoformat(scanned_at).timestamp()
        except Exception:
            last_ts = 0.0
    if last_ts > 0 and (now_ts - last_ts) < max_age_sec:
        return {"ok": True, "skipped": True, "reason": "fresh", "scannedAt": scanned_at}

    if not _RADAR_SCAN_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "already_scanning"}
    try:
        _LAST_AUTO_SCAN_TRY_TS = now_ts
        mod.scan_all(use_ai=False)
        fresh = get_radar_overview()
        return {"ok": True, "skipped": False, "scannedAt": fresh.get("scannedAt"), "providerCount": len(fresh.get("providers") or [])}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    finally:
        _RADAR_SCAN_LOCK.release()


def _safe_slug(raw_id: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", str(raw_id or "").strip().lower()).strip("-_")
    return slug[:48]


def generate_custom_provider_draft(radar_provider_id: str, *, activate: bool = False) -> dict[str, Any]:
    """Convert a radar-discovered OpenAI-compatible provider into a `providers/custom.d/` drop-in plugin."""
    target_id = str(radar_provider_id or "").strip()
    if not target_id:
        return {"ok": False, "error": "请指定 radar providerId"}

    ov = get_radar_overview()
    found = next((p for p in (ov.get("providers") or []) if str(p.get("id") or "") == target_id), None)
    if not found:
        return {"ok": False, "error": f"雷达清单中未找到渠道：{target_id}"}

    base_url = str(found.get("baseUrl") or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        return {"ok": False, "error": f"渠道 {target_id} 缺少有效的 OpenAI 兼容 baseUrl"}

    slug = _safe_slug(target_id)
    if not slug:
        return {"ok": False, "error": "无效的 providerId"}

    sample_models = [str(m).strip() for m in (found.get("sampleModels") or []) if str(m).strip()][:12]
    is_cn = any(k in str(found.get("region") or "") for k in ("国内", "中国", "CN"))
    env_key = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_") + "_API_KEY"

    plugin_obj = {
        "providerId": slug,
        "name": str(found.get("name") or slug),
        "region": "cn" if is_cn else "global",
        "regionLabel": "国内雷达" if is_cn else "海外雷达",
        "cnDirect": is_cn,
        "noCard": True,
        "freeTier": True,
        "tierBadge": str(found.get("kindLabel") or "免费雷达")[:12],
        "planStyle": "pro",
        "baseUrl": base_url,
        "portalUrl": str(found.get("portalUrl") or found.get("sourceUrl") or "").strip(),
        "defaultModel": sample_models[0] if sample_models else "auto",
        "freeModels": sample_models,
        "dailyLimit": 500,
        "rpmLimit": 20,
        "quotaNote": str(found.get("quota") or found.get("summary") or "")[:180],
        "localEnvKeys": [env_key],
        "extraHeaders": {},
        "capabilities": ["chat", "coding"],
    }

    custom_dir = pool_store.CUSTOM_PROVIDERS_DIR
    custom_dir.mkdir(parents=True, exist_ok=True)
    ext = ".json" if activate else ".json.draft"
    out_path = custom_dir / f"radar-{slug}{ext}"
    out_path.write_text(json.dumps(plugin_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    reloaded = None
    if activate:
        reloaded = pool_store.reload_custom_provider_presets()

    return {
        "ok": True,
        "activated": bool(activate),
        "providerId": slug,
        "filePath": str(out_path),
        "plugin": plugin_obj,
        "reloaded": reloaded,
    }


def update_radar_state(item_id: str, status: str) -> dict[str, Any]:
    mod = _load_radar_module()
    if mod is None:
        return {"ok": False, "error": "未配置外部羊毛雷达目录"}
    res = mod.update_user_state(item_id, status=status)
    ov = get_radar_overview()
    ov["stateUpdated"] = res
    return ov

#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Deduplicated Local macOS & Webhook Alert Engine
======================================================================
Dispatches rate-limited operational alerts when:
  - A channel hits a hard auth/billing/verification error (401/402/403)
  - A deprecated model is automatically healed
  - A free channel's remaining quota drops below threshold
  - Paid fallback spend approaches or hits the daily budget guard

Safety: NEVER includes plaintext API keys or secrets in alert titles/messages.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pool_store

_ALERT_LOCK = threading.RLock()
ALERTS_PATH = pool_store.DATA_DIR / "alerts.json"
DEFAULT_COOLDOWN_SEC = 6 * 3600  # 6 hours per dedup key


def _alerts_path() -> Path:
    return pool_store.DATA_DIR / "alerts.json"


def _load_alert_state() -> dict[str, Any]:
    path = _alerts_path()
    data = pool_store._read_json(path, {"schemaVersion": 1, "lastSent": {}, "items": []})
    if not isinstance(data, dict):
        data = {"schemaVersion": 1, "lastSent": {}, "items": []}
    if not isinstance(data.get("lastSent"), dict):
        data["lastSent"] = {}
    if not isinstance(data.get("items"), list):
        data["items"] = []
    return data


def _save_alert_state(data: dict[str, Any]) -> None:
    data["items"] = (data.get("items") or [])[-80:]
    pool_store._atomic_write(_alerts_path(), data)


def _send_macos_notification(title: str, message: str, subtitle: str = "") -> bool:
    if platform.system() != "Darwin":
        return False
    if os.environ.get("TOKENSPRING_DISABLE_OS_ALERTS") == "1":
        return False
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:180]
    script = f'display notification "{esc(message)}" with title "{esc(title)}"'
    if subtitle:
        script += f' subtitle "{esc(subtitle)}"'
    try:
        subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        return True
    except Exception:
        return False


def _send_webhook_async(url: str, alert_item: dict[str, Any]) -> None:
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return

    def _post() -> None:
        title = alert_item.get("title") or "算力泉 TokenSpring 告警"
        msg = alert_item.get("message") or ""
        action_url = alert_item.get("actionUrl") or ""
        text_body = f"【{title}】\n{msg}" + (f"\n处理链接：{action_url}" if action_url else "")
        low = url.lower()
        if "feishu.cn" in low or "larksuite.com" in low:
            payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text_body}}
        elif "qyapi.weixin.qq.com" in low:
            payload = {"msgtype": "text", "text": {"content": text_body}}
        elif "oapi.dingtalk.com" in low:
            payload = {"msgtype": "text", "text": {"content": text_body}}
        else:
            payload = {"source": "tokenspring", "alert": alert_item, "text": text_body}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "TokenSpring/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                resp.read(256)
        except Exception:
            pass

    threading.Thread(target=_post, daemon=True, name="tokenspring-alert-webhook").start()


def emit_alert(
    dedup_key: str,
    *,
    level: str = "warn",
    title: str,
    message: str,
    provider_id: str = "",
    account_id: str = "",
    action_url: str = "",
    cooldown_sec: int = DEFAULT_COOLDOWN_SEC,
    force_os_notify: bool = False,
) -> dict[str, Any]:
    """Record an alert and optionally dispatch macOS notification / Webhook (deduplicated)."""
    now_ts = time.time()
    settings = pool_store.load_settings()
    with _ALERT_LOCK:
        st = _load_alert_state()
        last_ts = float((st.get("lastSent") or {}).get(dedup_key) or 0.0)
        if cooldown_sec > 0 and (now_ts - last_ts) < cooldown_sec:
            return {"ok": True, "suppressed": True, "dedupKey": dedup_key}

        item = {
            "id": f"alt_{uuid.uuid4().hex[:10]}",
            "ts": pool_store.iso_now(),
            "dedupKey": dedup_key,
            "level": level,  # info | warn | error
            "title": str(title)[:120],
            "message": str(message)[:240],
            "providerId": provider_id,
            "accountId": account_id,
            "actionUrl": action_url,
            "acknowledged": False,
        }
        st["lastSent"][dedup_key] = now_ts
        st["items"].append(item)
        _save_alert_state(st)

    os_sent = False
    webhook_sent = False
    if settings.get("alertsEnabled", True):
        if level in ("warn", "error") or force_os_notify:
            os_sent = _send_macos_notification(f"算力泉 · {item['title']}", item["message"])
        wh = str(settings.get("alertWebhookUrl") or "").strip()
        if wh:
            _send_webhook_async(wh, item)
            webhook_sent = True

    return {
        "ok": True,
        "suppressed": False,
        "alert": item,
        "osNotified": os_sent,
        "webhookQueued": webhook_sent,
    }


def clear_alert_dedup(dedup_key: str) -> None:
    """Clear dedup cooldown when a channel recovers so future regressions alert promptly."""
    with _ALERT_LOCK:
        st = _load_alert_state()
        if dedup_key in st.get("lastSent", {}):
            st["lastSent"].pop(dedup_key, None)
            _save_alert_state(st)


def list_alerts(limit: int = 30, *, unread_only: bool = False) -> list[dict[str, Any]]:
    with _ALERT_LOCK:
        st = _load_alert_state()
        items = list(reversed(st.get("items") or []))
        if unread_only:
            items = [x for x in items if not x.get("acknowledged")]
        return items[: max(1, min(100, int(limit or 30)))]


def acknowledge_alerts(alert_ids: list[str] | None = None) -> dict[str, Any]:
    id_set = {str(x).strip() for x in (alert_ids or []) if str(x).strip()}
    with _ALERT_LOCK:
        st = _load_alert_state()
        changed = 0
        for item in st.get("items") or []:
            if not id_set or item.get("id") in id_set:
                if not item.get("acknowledged"):
                    item["acknowledged"] = True
                    changed += 1
        _save_alert_state(st)
    return {"ok": True, "acknowledged": changed}

#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Real-Time Dual-Track Free Token Sniffer Engine
=====================================================================
Dual-track real-time discovery & live SSE event broker (zero external deps):

  Track 1 — Fast Track (default every 10 min, HTTP ETag / 304 zero-overhead):
    * Live official free-model APIs: OpenRouter `/models`, Kilo Gateway `/models`,
      OpenCode Zen `/models`, OVHcloud AI Endpoints `/models`
    * Live curated free-API catalogs: mvalentsev/opencode.json,
      open-free-llm-api/status.json, ClawLabsAI/models.json
    * Diffs against persisted snapshots -> auto-probes S/A new models (3-in-1
      quality gate) & merges directly into connected channels, auto-enrolls
      healthy keyless channels, and emits instant events for brand-new platforms.

  Track 2 — Community Intelligence Track (default every 20 min, AI-denoised):
    * Public zero-CAPTCHA developer feeds: Hacker News (Algolia), GitHub Search
      (recent free LLM API repos), V2EX (latest + hot), NodeSeek RSS, Dev.to,
      Lobsters AI
    * Stage 1: Deterministic bilingual (EN + ZH) relevance + anti-spam pre-filter
    * Stage 2: Local `auto:free` ($0, low-priority) structured JSON extraction
      (provider name, official URL, baseUrl, quota summary, no-card/CN flags,
      confidence score) with heuristic fallback + read-only `/models` liveness check.

  Real-Time Output:
    * Persisted event feed (`data/sniffer-events.json`, zero secrets)
    * Thread-safe SSE pub/sub broker (`GET /api/sniffer/stream`)
    * Deduplicated macOS desktop popups & Webhook forwarding via `alerts.py`
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import html
import json
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import alerts
import discovery_engine
import gateway_engine
import model_quality
import pool_store

USER_AGENT = "TokenSpring-Sniffer/1.0 (+https://github.com/diankourenxia/tokenspring)"

_STATE_LOCK = threading.RLock()
_FAST_LOCK = threading.Lock()
_COMM_LOCK = threading.Lock()
_EDITOR_LOCK = threading.Lock()
_SUB_LOCK = threading.Lock()
_SUBSCRIBERS: set[queue.Queue[dict[str, Any]]] = set()

MAX_PERSISTED_EVENTS = 150
MAX_SEEN_COMMUNITY_IDS = 1800

# ─────────────────────────────────────────────────────────────────────────────
# Verified Live Upstream Sources (Zero-CAPTCHA, Public APIs & RSS)
# ─────────────────────────────────────────────────────────────────────────────

FAST_SOURCES: list[dict[str, str]] = [
    {
        "id": "openrouter_models",
        "name": "OpenRouter 官方 :free",
        "url": "https://openrouter.ai/api/v1/models",
        "kind": "models_api",
        "providerId": "openrouter",
    },
    {
        "id": "kilo_models",
        "name": "Kilo Gateway 免费模型",
        "url": "https://api.kilo.ai/api/gateway/models",
        "kind": "models_api",
        "providerId": "kilo-code",
    },
    {
        "id": "opencode_zen",
        "name": "OpenCode Zen 免Key",
        "url": "https://opencode.ai/zen/v1/models",
        "kind": "models_api",
        "providerId": "opencode-zen",
    },
    {
        "id": "ovh_models",
        "name": "OVHcloud AI Endpoints",
        "url": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/models",
        "kind": "models_api",
        "providerId": "ovhcloud-ai-endpoints",
    },
    {
        "id": "mvalentsev_opencode",
        "name": "Awesome Free AI (90+源)",
        "url": "https://raw.githubusercontent.com/mvalentsev/awesome-free-ai-coding/main/configs/opencode.json",
        "kind": "catalog",
        "providerId": "",
    },
    {
        "id": "freellm_status",
        "name": "FreeLLM APIs 实测榜",
        "url": "https://raw.githubusercontent.com/open-free-llm-api/awesome-freellm-apis/main/status.json",
        "kind": "catalog",
        "providerId": "",
    },
    {
        "id": "clawlabs_models",
        "name": "ClawLabs 免费模型榜",
        "url": "https://raw.githubusercontent.com/ClawLabsAI/free-ai-models/main/data/models.json",
        "kind": "catalog",
        "providerId": "",
    },
]

COMMUNITY_SOURCES: list[dict[str, str]] = [
    {
        "id": "hn_algolia",
        "name": "Hacker News",
        "region": "global",
        "url": "https://hn.algolia.com/api/v1/search_by_date?query=free+llm+api&tags=story&hitsPerPage=18",
        "extraUrl": "https://hn.algolia.com/api/v1/search_by_date?query=free+api+credits+AI&tags=story&hitsPerPage=18",
    },
    {
        "id": "hn_editors",
        "name": "HN 编辑器福利",
        "region": "global",
        "url": "https://hn.algolia.com/api/v1/search_by_date?query=cursor+OR+windsurf+OR+trae+OR+kiro+OR+zed+OR+cline+OR+copilot+free&tags=story&hitsPerPage=15",
    },
    {
        "id": "github_search",
        "name": "GitHub 新仓",
        "region": "global",
        "url": "https://api.github.com/search/repositories?q=%22free+llm+api%22+OR+%22free+ai+api%22+OR+%22free+openai+api%22&sort=updated&order=desc&per_page=15",
    },
    {
        "id": "v2ex_cn",
        "name": "V2EX",
        "region": "cn",
        "url": "https://www.v2ex.com/api/topics/latest.json",
        "extraUrl": "https://www.v2ex.com/api/topics/hot.json",
    },
    {
        "id": "nodeseek_rss",
        "name": "NodeSeek",
        "region": "cn",
        "url": "https://rss.nodeseek.com/",
    },
    {
        "id": "devto_llm",
        "name": "Dev.to",
        "region": "global",
        "url": "https://dev.to/api/articles?tag=llm&per_page=18",
    },
    {
        "id": "lobsters_ai",
        "name": "Lobsters AI",
        "region": "global",
        "url": "https://lobste.rs/t/ai.json",
    },
]

# Official AI Editor & Coding Agent Release/Changelog Feeds (Zero-CAPTCHA, ETag 304)
EDITOR_SOURCES: list[dict[str, str]] = [
    {
        "id": "editor_cline",
        "name": "Cline Releases",
        "editor": "Cline",
        "format": "atom",
        "url": "https://github.com/cline/cline/releases.atom",
        "homeUrl": "https://github.com/cline/cline/releases",
    },
    {
        "id": "editor_roocode",
        "name": "Roo Code Releases",
        "editor": "Roo Code",
        "format": "atom",
        "url": "https://github.com/RooCodeInc/Roo-Code/releases.atom",
        "homeUrl": "https://github.com/RooCodeInc/Roo-Code/releases",
    },
    {
        "id": "editor_kilocode",
        "name": "Kilo Code Releases",
        "editor": "Kilo Code",
        "format": "atom",
        "url": "https://github.com/Kilo-Org/kilocode/releases.atom",
        "homeUrl": "https://github.com/Kilo-Org/kilocode/releases",
    },
    {
        "id": "editor_opencode",
        "name": "OpenCode Releases",
        "editor": "OpenCode",
        "format": "atom",
        "url": "https://github.com/anomalyco/opencode/releases.atom",
        "homeUrl": "https://github.com/anomalyco/opencode/releases",
    },
    {
        "id": "editor_zed",
        "name": "Zed Releases",
        "editor": "Zed",
        "format": "atom",
        "url": "https://github.com/zed-industries/zed/releases.atom",
        "homeUrl": "https://github.com/zed-industries/zed/releases",
    },
    {
        "id": "editor_continue",
        "name": "Continue Releases",
        "editor": "Continue",
        "format": "atom",
        "url": "https://github.com/continuedev/continue/releases.atom",
        "homeUrl": "https://github.com/continuedev/continue/releases",
    },
    {
        "id": "editor_copilot_rss",
        "name": "GitHub Copilot 日志",
        "editor": "GitHub Copilot",
        "format": "rss",
        "url": "https://github.blog/changelog/label/copilot/feed/",
        "homeUrl": "https://github.blog/changelog/label/copilot/",
    },
    {
        "id": "editor_kiro",
        "name": "AWS Kiro 日志",
        "editor": "AWS Kiro",
        "format": "html",
        "url": "https://kiro.dev/changelog/",
        "homeUrl": "https://kiro.dev/changelog/",
    },
    {
        "id": "editor_cursor",
        "name": "Cursor 官方日志",
        "editor": "Cursor",
        "format": "html",
        "url": "https://cursor.com/changelog",
        "homeUrl": "https://cursor.com/changelog",
    },
    {
        "id": "editor_windsurf",
        "name": "Windsurf 官方日志",
        "editor": "Windsurf",
        "format": "html",
        "url": "https://windsurf.com/changelog",
        "homeUrl": "https://windsurf.com/changelog",
    },
]

# Bilingual pre-filter regexes (Stage 1 deterministic filter)
_AI_SIGNAL_RE = re.compile(
    r"(llm|openai|anthropic|claude|gpt|deepseek|qwen|glm|gemini|kimi|minimax|nemotron|gemma|"
    r"openrouter|siliconflow|modelscope|dashscope|volcengine|groq|nim\b|inference|ai\s*api|"
    r"token|tokens|大模型|模型|算力|中转|推理|百炼|方舟|魔搭|硅基|智谱|混元|豆包|千问|免费api)",
    re.IGNORECASE,
)
_EDITOR_NAME_RE = re.compile(
    r"(\bcursor\b|\bwindsurf\b|\btrae\b|\bkiro\b|\bqoder\b|\bcodebuddy\b|\bzed\b|\bcline\b|"
    r"roo[\s-]?code|kilo[\s-]?code|opencode|github\s*copilot|augment\s*code|continue\.dev|"
    r"marscode|void\s*editor|pearai|통의|通义灵码|文心快码|智谱\s*codegeex|ai\s*ide|ai\s*编辑器|编程助手)",
    re.IGNORECASE,
)
_FREE_SIGNAL_RE = re.compile(
    r"(\bfree\b|free[\s-]tier|free[\s-]api|free[\s-]credit|free[\s-]token|free[\s-]model|free[\s-]trial|"
    r"free[\s-]pro|0\s*credit|0x\s*credit|complimentary|stealth\s+model|bonus\s+credit|gratis|keyless|"
    r"no[\s-]card|zero[\s-]cost|open[\s-]access|\$0\b|:free|免费|白嫖|公益|送\s*\d+|百万\s*token|"
    r"亿\s*token|免费额度|体验金|代金券|羊毛|零成本|不限次|限免|限时免费|零积分|福利|公测)",
    re.IGNORECASE,
)
_EDITOR_FREE_OFFER_RE = re.compile(
    r"(free\s+(?:model|tier|credit|quota|trial|access|preview|month|plan|usage|requests?|tokens?|inference|pro)|"
    r"(?:models?|claude|gemini|deepseek|qwen|glm|gpt|sonnet|opus)\s+(?:is|are|now)?\s*free|"
    r"\bfree\b[^.\n]{0,45}(?:model|credit|quota|token|tier|pro|claude|gemini|deepseek|sonnet|opus|qwen|glm)|"
    r"0\s*credits?|0x\s*(?:credit|multiplier|cost)|zero[\s-]cost|complimentary|stealth\s+model|bonus\s+credits?|"
    r"promo\s+credits?|limited[\s-]time\s+free|免费额度|限时免费|限免|免费使用|免费开放|送\s*\d+\s*(?:次|万|美金|\$|credit|积分)|"
    r"零积分|免费\s*pro|免费公测)",
    re.IGNORECASE,
)
_FALSE_FREE_RE = re.compile(
    r"(feel\s+free|free\s+to\s+(?:reach|contact|open|submit|ask|try|use\s+issues)|bug[\s-]free|free\s+up\s+(?:memory|space|disk|ram)|"
    r"memory[\s-]free|hassle[\s-]free|distraction[\s-]free|hands[\s-]free|error[\s-]free|free[\s-]form|conflict[\s-]free|lock[\s-]free)",
    re.IGNORECASE,
)
_API_ACTION_RE = re.compile(
    r"(\bapi\b|endpoint|v1/|base_?url|openai[\s-]compat|sdk|router|gateway|credit|token|quota|key|"
    r"接口|中转|额度|密钥|key|token|公益站|聚合|接入|调用|白嫖)",
    re.IGNORECASE,
)
_SPAM_OR_NOISE_RE = re.compile(
    r"(破解|盗号|拼车|合租|出号|收号|卖号|求购|代充|低价出|闲鱼|发卡网|小黄鱼|aff\s*链接|"
    r"cursor2api|kiro2api|windsurf2api|trae2api|copilot2api|逆向反代|白嫖脚本|无限续杯|无限重置|"
    r"cracked|leaked\s+key|stolen\s+key|buy\s+account|selling\s+account|torrent|vpn\s*节点|机场|梯子)",
    re.IGNORECASE,
)
_URL_IN_TEXT_RE = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")
_BASE_URL_HINT_RE = re.compile(r"https?://[A-Za-z0-9._-]+(?::\d+)?(?:/[A-Za-z0-9._/-]*)?/v1\b")


def _state_path() -> Path:
    return pool_store.DATA_DIR / "sniffer-state.json"


def _events_path() -> Path:
    return pool_store.DATA_DIR / "sniffer-events.json"


def _default_state() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "fastBaselineReady": False,
        "lastFastRunAt": "",
        "lastFastRunTs": 0.0,
        "lastCommunityRunAt": "",
        "lastCommunityRunTs": 0.0,
        "lastEditorRunAt": "",
        "lastEditorRunTs": 0.0,
        "totalFastRuns": 0,
        "totalCommunityRuns": 0,
        "totalEditorRuns": 0,
        "totalHits304": 0,
        "sources": {},
        "fastModels": {},
        "fastProviders": [],
        "seenCommunityIds": [],
        "seenEditorIds": [],
    }


def _load_state() -> dict[str, Any]:
    with _STATE_LOCK:
        st = pool_store._read_json(_state_path(), None)
        if not isinstance(st, dict):
            return _default_state()
        base = _default_state()
        base.update(st)
        for key in ("sources", "fastModels"):
            if not isinstance(base.get(key), dict):
                base[key] = {}
        for key in ("fastProviders", "seenCommunityIds", "seenEditorIds"):
            if not isinstance(base.get(key), list):
                base[key] = []
        return base


def _save_state(st: dict[str, Any]) -> None:
    with _STATE_LOCK:
        st["updatedAt"] = pool_store.iso_now()
        if len(st.get("seenCommunityIds") or []) > MAX_SEEN_COMMUNITY_IDS:
            st["seenCommunityIds"] = list(st["seenCommunityIds"])[-MAX_SEEN_COMMUNITY_IDS:]
        if len(st.get("seenEditorIds") or []) > MAX_SEEN_COMMUNITY_IDS:
            st["seenEditorIds"] = list(st["seenEditorIds"])[-MAX_SEEN_COMMUNITY_IDS:]
        pool_store._atomic_write(_state_path(), st)


def _load_events_doc() -> dict[str, Any]:
    with _STATE_LOCK:
        doc = pool_store._read_json(_events_path(), None)
        if not isinstance(doc, dict):
            return {"schemaVersion": 1, "seq": 0, "items": []}
        if not isinstance(doc.get("items"), list):
            doc["items"] = []
        doc["seq"] = int(doc.get("seq") or 0)
        return doc


def _save_events_doc(doc: dict[str, Any]) -> None:
    with _STATE_LOCK:
        doc["items"] = (doc.get("items") or [])[-MAX_PERSISTED_EVENTS:]
        doc["updatedAt"] = pool_store.iso_now()
        pool_store._atomic_write(_events_path(), doc)


# ─────────────────────────────────────────────────────────────────────────────
# Thread-Safe SSE Event Broker
# ─────────────────────────────────────────────────────────────────────────────

def _broadcast_sse(event_type: str, payload: dict[str, Any], seq: int = 0) -> None:
    msg = {"event": event_type, "id": seq, "data": payload}
    with _SUB_LOCK:
        dead: list[queue.Queue[dict[str, Any]]] = []
        for q in _SUBSCRIBERS:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
            except Exception:
                dead.append(q)
        for q in dead:
            _SUBSCRIBERS.discard(q)


def subscribe() -> tuple[dict[str, Any], queue.Queue[dict[str, Any]]]:
    """Register an SSE client and return (initial_status_snapshot, event_queue)."""
    q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=64)
    with _SUB_LOCK:
        _SUBSCRIBERS.add(q)
    return get_sniffer_status(), q


def unsubscribe(q: queue.Queue[dict[str, Any]]) -> None:
    with _SUB_LOCK:
        _SUBSCRIBERS.discard(q)


def subscriber_count() -> int:
    with _SUB_LOCK:
        return len(_SUBSCRIBERS)


def record_event(
    *,
    kind: str,  # model_enrolled | new_model | keyless_enrolled | new_provider | community_lead
    track: str,  # fast | community
    title: str,
    summary: str,
    source_id: str,
    source_name: str,
    score: int = 75,
    provider_id: str = "",
    provider_name: str = "",
    model_id: str = "",
    url: str = "",
    base_url: str = "",
    cn_direct: bool = False,
    no_card: bool = True,
    ai_verified: bool = False,
    endpoint_alive: bool | None = None,
    models: list[str] | None = None,
    est_tokens: int = 0,
    est_tokens_label: str = "",
    est_tokens_basis: str = "",
    dedup_key: str = "",
    notify_desktop: bool = False,
) -> dict[str, Any] | None:
    """Persist a deduplicated sniff finding, broadcast via SSE, and optionally pop macOS alert."""
    dkey = dedup_key or f"{kind}:{provider_id}:{model_id}:{url}"[:160]
    if not est_tokens_label:
        est_cat = "editor" if (kind == "editor_quota" or track == "editor") else "api"
        est_info = pool_store.estimate_tokens_from_text(f"{title} {summary}", category=est_cat)
        est_tokens = int(est_tokens or est_info["estTokens"])
        est_tokens_label = est_info["estTokensLabel"]
        est_tokens_basis = est_tokens_basis or est_info["estTokensBasis"]
    with _STATE_LOCK:
        doc = _load_events_doc()
        # Dedup against existing persisted items (avoid duplicate cards across restarts)
        for existing in doc["items"][-80:]:
            if existing.get("dedupKey") == dkey and existing.get("status") != "expired":
                return None
        doc["seq"] = int(doc.get("seq") or 0) + 1
        seq = doc["seq"]
        evt = {
            "id": f"snf_{uuid.uuid4().hex[:10]}",
            "seq": seq,
            "ts": pool_store.iso_now(),
            "dedupKey": dkey,
            "kind": kind,
            "track": track,
            "title": str(title)[:140],
            "summary": str(summary)[:320],
            "sourceId": source_id,
            "sourceName": source_name,
            "score": max(0, min(100, int(score))),
            "providerId": provider_id,
            "providerName": provider_name,
            "modelId": model_id,
            "url": url,
            "baseUrl": base_url,
            "cnDirect": bool(cn_direct),
            "noCard": bool(no_card),
            "aiVerified": bool(ai_verified),
            "endpointAlive": endpoint_alive,
            "models": list(models or [])[:8],
            "estTokens": int(est_tokens or 0),
            "estTokensLabel": str(est_tokens_label or "")[:32],
            "estTokensBasis": str(est_tokens_basis or "")[:80],
            "read": False,
            "status": "new",  # new | saved | dismissed | activated
        }
        doc["items"].append(evt)
        _save_events_doc(doc)

    _broadcast_sse("sniff_hit", evt, seq=seq)

    settings = pool_store.load_settings()
    min_score = int(settings.get("snifferMinNotifyScore") or 72)
    want_popup = bool(settings.get("snifferDesktopNotify", True))
    if notify_desktop and evt["score"] >= min_score:
        alerts.emit_alert(
            f"sniffer:{dkey}",
            level="info",
            title=f"实时嗅探 · {evt['title']}"[:120],
            message=evt["summary"][:220],
            provider_id=provider_id,
            action_url=url,
            cooldown_sec=24 * 3600,
            force_os_notify=want_popup,
        )
    return evt


# ─────────────────────────────────────────────────────────────────────────────
# Conditional HTTP Fetcher (ETag / If-None-Match -> 304 Zero Overhead)
# ─────────────────────────────────────────────────────────────────────────────

def _fetch_conditional(
    url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    force: bool = False,
    timeout: int = 12,
) -> dict[str, Any]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/xml, text/xml, text/plain, */*",
    }
    if not force:
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
    req = urllib.request.Request(url, headers=headers)
    opener = gateway_engine._opener_for_url(url)
    t0 = time.time()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(2_500_000)
            return {
                "ok": True,
                "status": int(getattr(resp, "status", 200) or 200),
                "notModified": False,
                "etag": str(resp.headers.get("ETag") or etag or ""),
                "lastModified": str(resp.headers.get("Last-Modified") or last_modified or ""),
                "body": raw.decode("utf-8", errors="replace"),
                "latencyMs": int((time.time() - t0) * 1000),
                "error": "",
            }
    except urllib.error.HTTPError as he:
        lat = int((time.time() - t0) * 1000)
        if int(he.code) == 304:
            return {
                "ok": True,
                "status": 304,
                "notModified": True,
                "etag": str(he.headers.get("ETag") or etag or "") if he.headers else etag,
                "lastModified": str(he.headers.get("Last-Modified") or last_modified or "") if he.headers else last_modified,
                "body": "",
                "latencyMs": lat,
                "error": "",
            }
        return {
            "ok": False,
            "status": int(he.code),
            "notModified": False,
            "etag": etag,
            "lastModified": last_modified,
            "body": "",
            "latencyMs": lat,
            "error": f"HTTP {he.code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": 0,
            "notModified": False,
            "etag": etag,
            "lastModified": last_modified,
            "body": "",
            "latencyMs": int((time.time() - t0) * 1000),
            "error": str(exc)[:140],
        }


def _extract_free_models_from_api(provider_id: str, raw_obj: Any) -> list[dict[str, Any]]:
    """Normalize `/models` payloads from OpenRouter / Kilo / OpenCode Zen / OVH."""
    items = raw_obj.get("data") if isinstance(raw_obj, dict) else (raw_obj if isinstance(raw_obj, list) else [])
    out: list[dict[str, Any]] = []
    now_ts = time.time()
    for m in items or []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("name") or "").strip()
        if not mid or mid.startswith("~") or discovery_engine._NON_CHAT_RE.search(mid):
            continue
        pricing = m.get("pricing") if isinstance(m.get("pricing"), dict) else {}
        if provider_id in ("openrouter", "kilo-code"):
            is_free = mid.endswith(":free") or mid in ("openrouter/free", "kilo/auto-free")
            if not is_free and pricing:
                try:
                    is_free = float(pricing.get("prompt")) == 0.0 and float(pricing.get("completion")) == 0.0
                except Exception:
                    is_free = False
            if not is_free:
                continue
        created = float(m.get("created") or 0)
        age_days = round((now_ts - created) / 86400.0, 1) if created > 1_000_000_000 else None
        out.append({
            "id": mid,
            "name": str(m.get("name") or mid),
            "contextLength": int(m.get("context_length") or m.get("contextLength") or 0),
            "ageDays": age_days,
            "isNew7d": bool(age_days is not None and age_days <= 7.5),
        })
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Track 1: Fast Track (Official Live Models + Curated Catalog ETag Diff)
# ─────────────────────────────────────────────────────────────────────────────

def run_fast_track(*, force: bool = False, probe_new: bool = True) -> dict[str, Any]:
    """Run one fast-track ETag diff sweep across live free-model APIs & curated catalogs."""
    if not _FAST_LOCK.acquire(blocking=False):
        return {"ok": True, "busy": True, "track": "fast", "message": "快轨嗅探正在运行中"}

    t0 = time.time()
    try:
        settings = pool_store.load_settings()
        min_tier = str(settings.get("minModelQualityTier") or "A").strip().upper()
        blocked = settings.get("blockedModelPatterns") or []
        auto_enroll_keyless = bool(settings.get("discoveryAutoEnrollKeyless", True))

        state = _load_state()
        is_baseline_seed = not bool(state.get("fastBaselineReady"))
        src_meta = state["sources"]

        # Fetch all 7 fast sources concurrently with ETag headers
        fetched: dict[str, dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=7) as ex:
            fmap = {}
            for src in FAST_SOURCES:
                prev = src_meta.get(src["id"]) or {}
                fmap[
                    ex.submit(
                        _fetch_conditional,
                        src["url"],
                        etag=str(prev.get("etag") or ""),
                        last_modified=str(prev.get("lastModified") or ""),
                        force=force or is_baseline_seed,
                        timeout=12,
                    )
                ] = src
            for fut in concurrent.futures.as_completed(fmap):
                src = fmap[fut]
                try:
                    fetched[src["id"]] = fut.result()
                except Exception as exc:
                    fetched[src["id"]] = {"ok": False, "status": 0, "notModified": False, "body": "", "error": str(exc)[:120]}

        now_iso = pool_store.iso_now()
        hits_304 = 0
        changed_sources: list[str] = []
        ok_count = 0
        new_events: list[dict[str, Any]] = []
        parsed_catalogs: dict[str, Any] = {}
        models_by_provider: dict[str, list[dict[str, Any]]] = {}

        for src in FAST_SOURCES:
            sid = src["id"]
            res = fetched.get(sid) or {}
            prev = dict(src_meta.get(sid) or {})
            prev.update({
                "id": sid,
                "name": src["name"],
                "track": "fast",
                "lastCheckedAt": now_iso,
                "lastStatus": int(res.get("status") or 0),
                "latencyMs": int(res.get("latencyMs") or 0),
                "lastError": str(res.get("error") or ""),
            })
            if res.get("ok"):
                ok_count += 1
                prev["etag"] = str(res.get("etag") or prev.get("etag") or "")
                prev["lastModified"] = str(res.get("lastModified") or prev.get("lastModified") or "")
                if res.get("notModified"):
                    hits_304 += 1
                    prev["hitCount304"] = int(prev.get("hitCount304") or 0) + 1
                else:
                    prev["hitCount200"] = int(prev.get("hitCount200") or 0) + 1
                    prev["lastChangedAt"] = now_iso
                    try:
                        obj = json.loads(res.get("body") or "{}")
                    except Exception as exc:
                        prev["lastError"] = f"JSON parse error: {str(exc)[:80]}"
                        obj = None
                    if obj is not None:
                        if src["kind"] == "models_api":
                            models_by_provider[src["providerId"]] = _extract_free_models_from_api(src["providerId"], obj)
                            prev["itemCount"] = len(models_by_provider[src["providerId"]])
                        else:
                            parsed_catalogs[sid] = obj
                            changed_sources.append(sid)
            src_meta[sid] = prev

        # Index connected accounts for zero-spend auto-enrollment of newly dropped S/A free models
        pool_accounts = pool_store.load_pool_raw().get("accounts") or []
        accounts_by_pid: dict[str, list[dict[str, Any]]] = {}
        for a in pool_accounts:
            if a.get("enabled") and a.get("apiKey"):
                accounts_by_pid.setdefault(str(a.get("providerId") or ""), []).append(a)

        fast_models_state: dict[str, list[str]] = state["fastModels"]
        probes_left = 6 if probe_new else 0

        # 1) Diff live official `/models` endpoints
        for pid, mlist in models_by_provider.items():
            cur_ids = [m["id"] for m in mlist]
            prev_ids = set(fast_models_state.get(pid) or [])
            if is_baseline_seed or not prev_ids:
                # Seed baseline cleanly; on baseline seed still highlight genuinely fresh (<=7d) S/A OpenRouter models
                if pid == "openrouter":
                    for m in mlist:
                        if not m.get("isNew7d"):
                            continue
                        if not model_quality.is_model_allowed(m["id"], min_tier=min_tier, provider_id=pid, blocked_patterns=blocked):
                            continue
                        q = model_quality.classify_model(m["id"], provider_id=pid)
                        existing_in_acc = any(m["id"] in (a.get("models") or []) for a in accounts_by_pid.get(pid, []))
                        if existing_in_acc:
                            continue
                        evt = record_event(
                            kind="new_model",
                            track="fast",
                            title=f"OpenRouter 7日内新上免费旗舰 {m['id']}",
                            summary=f"[{q['tier']}级 Q={q['score']}] 上下文 {int((m.get('contextLength') or 0)/1000)}K · 发现于 OpenRouter 实时 :free 池",
                            source_id="openrouter_models",
                            source_name="OpenRouter 官方 :free",
                            score=min(98, max(74, int(q["score"]))),
                            provider_id=pid,
                            provider_name="OpenRouter",
                            model_id=m["id"],
                            url="https://openrouter.ai/models?max_price=0",
                            no_card=True,
                            models=[m["id"]],
                            dedup_key=f"fast:new_model:{pid}:{m['id']}",
                            notify_desktop=False,
                        )
                        if evt:
                            new_events.append(evt)
                fast_models_state[pid] = cur_ids[:200]
                continue

            added_ids = [mid for mid in cur_ids if mid not in prev_ids]
            if added_ids:
                changed_sources.append(f"{pid}_models")
            for mid in added_ids:
                if not model_quality.is_model_allowed(mid, min_tier=min_tier, provider_id=pid, blocked_patterns=blocked):
                    continue
                q = model_quality.classify_model(mid, provider_id=pid)
                preset = pool_store.PRESET_BY_ID.get(pid) or {}
                pname = str(preset.get("name") or pid)
                enrolled_now = False
                lat_ms = 0

                # Auto-probe & merge directly into connected account if available
                conn_accs = accounts_by_pid.get(pid) or []
                if conn_accs and probes_left > 0 and all(mid not in (a.get("models") or []) for a in conn_accs):
                    probes_left -= 1
                    acc0 = conn_accs[0]
                    ok_p, _, lat_ms, _ = discovery_engine._probe_single_model(acc0, mid, timeout=12)
                    if ok_p:
                        with pool_store._LOCK:
                            fp = pool_store.load_pool_raw()
                            for a in fp["accounts"]:
                                if a["id"] == acc0["id"]:
                                    ms = list(a.get("models") or [])
                                    if mid not in ms:
                                        ms.append(mid)
                                        a["models"] = ms[:24]
                                    break
                            pool_store.save_pool_raw(fp)
                        enrolled_now = True

                evt = record_event(
                    kind="model_enrolled" if enrolled_now else "new_model",
                    track="fast",
                    title=(f"新免费模型已自动验活入池：{mid}" if enrolled_now else f"{pname} 新上线免费模型：{mid}"),
                    summary=(
                        f"[{q['tier']}级 Q={q['score']}] {pname} 刚刚上线 `{mid}`，"
                        + (f"3合1探活通过 ({lat_ms}ms) 并已自动并入号池轮转！" if enrolled_now else "已通过质量门禁，可一键加入通道。")
                    ),
                    source_id=f"{pid}_models",
                    source_name=f"{pname} 官方实时列表",
                    score=min(99, max(78, int(q["score"]) + (5 if enrolled_now else 0))),
                    provider_id=pid,
                    provider_name=pname,
                    model_id=mid,
                    url=str(preset.get("portalUrl") or ""),
                    base_url=str(preset.get("baseUrl") or ""),
                    cn_direct=bool(preset.get("cnDirect")),
                    no_card=bool(preset.get("noCard", True)),
                    models=[mid],
                    dedup_key=f"fast:model:{pid}:{mid}",
                    notify_desktop=True,
                )
                if evt:
                    new_events.append(evt)
            fast_models_state[pid] = cur_ids[:200]

        # 2) Diff curated catalogs when changed (mvalentsev + freellm_status)
        if parsed_catalogs:
            discovered_provs: dict[str, dict[str, Any]] = {}
            mv = parsed_catalogs.get("mvalentsev_opencode")
            if isinstance(mv, dict) and isinstance(mv.get("provider"), dict):
                src_meta["mvalentsev_opencode"]["itemCount"] = len(mv["provider"])
                for raw_pid, cfg in mv["provider"].items():
                    if not isinstance(cfg, dict):
                        continue
                    opts = cfg.get("options") if isinstance(cfg.get("options"), dict) else {}
                    burl = str(opts.get("baseURL") or "").strip().rstrip("/")
                    if not burl.startswith(("http://", "https://")):
                        continue
                    name = str(cfg.get("name") or raw_pid).strip()
                    pid = discovery_engine._canonical_pid(raw_pid, name)
                    api_spec = str(opts.get("apiKey") or "").strip()
                    is_keyless = not api_spec or api_spec.lower() in ("none", "no-key", "keyless")
                    mods = [
                        str(x).strip()
                        for x in (cfg.get("models") or {}).keys()
                        if str(x).strip() and not str(x).strip().startswith("~") and not discovery_engine._NON_CHAT_RE.search(str(x))
                    ]
                    is_cn = bool(discovery_engine._CN_HINT_RE.search(f"{pid} {name} {burl}")) and "intl" not in burl.lower()
                    discovered_provs[pid] = {
                        "providerId": pid,
                        "name": name,
                        "baseUrl": burl,
                        "isKeyless": is_keyless,
                        "cnDirect": is_cn,
                        "models": mods,
                        "sourceId": "mvalentsev_opencode",
                        "sourceName": "Awesome Free AI (90+源)",
                    }

            fl = parsed_catalogs.get("freellm_status")
            if isinstance(fl, dict) and isinstance(fl.get("providers"), list):
                src_meta["freellm_status"]["itemCount"] = len(fl["providers"])
                for p in fl["providers"]:
                    if not isinstance(p, dict):
                        continue
                    pid = discovery_engine._canonical_pid(str(p.get("slug") or ""), str(p.get("provider") or ""))
                    if not pid:
                        continue
                    rec = discovered_provs.setdefault(pid, {
                        "providerId": pid,
                        "name": str(p.get("provider") or pid),
                        "baseUrl": str(p.get("base_url") or "").strip().rstrip("/"),
                        "isKeyless": False,
                        "cnDirect": False,
                        "models": [],
                        "sourceId": "freellm_status",
                        "sourceName": "FreeLLM APIs 实测榜",
                    })
                    if p.get("api_key_url"):
                        rec["portalUrl"] = str(p["api_key_url"]).strip()
                    if p.get("tagline"):
                        rec["quota"] = str(p["tagline"]).strip()

            cl = parsed_catalogs.get("clawlabs_models")
            if isinstance(cl, dict) and isinstance(cl.get("models"), list):
                src_meta["clawlabs_models"]["itemCount"] = len(cl["models"])

            known_provs = set(state.get("fastProviders") or [])
            if is_baseline_seed or not known_provs:
                state["fastProviders"] = sorted(discovered_provs.keys())
            else:
                brand_new_pids = [
                    pid for pid in discovered_provs
                    if pid not in known_provs
                    and pid not in accounts_by_pid
                    and pid not in discovery_engine.EXCLUDED_OPPORTUNITY_IDS
                    and not pool_store.is_retired_or_paid_provider(pid)
                ]
                for pid in brand_new_pids:
                    rec = discovered_provs[pid]
                    qual_mods = [
                        m for m in (rec.get("models") or [])
                        if model_quality.is_model_allowed(m, min_tier=min_tier, provider_id=pid, blocked_patterns=blocked)
                    ]
                    if not qual_mods and not rec.get("quota"):
                        continue
                    # Auto-probe & enroll if keyless!
                    enrolled_keyless = False
                    if rec.get("isKeyless") and auto_enroll_keyless and qual_mods and probes_left > 0:
                        probes_left -= 1
                        test_acc = {"baseUrl": rec["baseUrl"], "apiKey": "no-key", "extraHeaders": {}}
                        ok_k, _, lat_k, _ = discovery_engine._probe_single_model(test_acc, qual_mods[0], timeout=12)
                        if ok_k:
                            plugin_obj = discovery_engine._build_plugin_dict(rec)
                            pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
                            slug = re.sub(r"[^a-z0-9_-]+", "-", pid.lower()).strip("-_")[:48]
                            (pool_store.CUSTOM_PROVIDERS_DIR / f"radar-{slug}.json").write_text(
                                json.dumps(plugin_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                            )
                            pool_store.reload_custom_provider_presets()
                            pool_store.upsert_account({
                                "providerId": pid,
                                "alias": f"{rec['name']} · 实时嗅探免Key",
                                "apiKey": "no-key",
                                "defaultModel": qual_mods[0],
                                "models": qual_mods[:10],
                                "keySource": "sniffer_keyless",
                                "inPool": True,
                                "enabled": True,
                                "priority": 50,
                            })
                            enrolled_keyless = True
                            evt = record_event(
                                kind="keyless_enrolled",
                                track="fast",
                                title=f"新免 Key 免费平台已自动入池：{rec['name']}",
                                summary=f"实测模型 `{qual_mods[0]}` 通过 ({lat_k}ms)，已自动建预设并加入本地号池！",
                                source_id=rec["sourceId"],
                                source_name=rec["sourceName"],
                                score=95,
                                provider_id=pid,
                                provider_name=rec["name"],
                                model_id=qual_mods[0],
                                url=str(rec.get("portalUrl") or rec.get("baseUrl") or ""),
                                base_url=rec["baseUrl"],
                                cn_direct=bool(rec.get("cnDirect")),
                                no_card=True,
                                endpoint_alive=True,
                                models=qual_mods[:6],
                                dedup_key=f"fast:keyless:{pid}",
                                notify_desktop=True,
                            )
                            if evt:
                                new_events.append(evt)
                    if not enrolled_keyless:
                        sc = 86 if rec.get("cnDirect") else (82 if rec.get("isKeyless") else 78)
                        if any(discovery_engine._HOT_MODEL_RE.search(m) for m in qual_mods):
                            sc = min(96, sc + 8)
                        evt = record_event(
                            kind="new_provider",
                            track="fast",
                            title=f"新免费 API 平台上线：{rec['name']}",
                            summary=(
                                (f"{rec.get('quota')} · " if rec.get("quota") else "")
                                + f"含 {len(qual_mods)} 个高质量模型：" + ", ".join(qual_mods[:4])
                            ),
                            source_id=rec["sourceId"],
                            source_name=rec["sourceName"],
                            score=sc,
                            provider_id=pid,
                            provider_name=rec["name"],
                            url=str(rec.get("portalUrl") or rec.get("baseUrl") or ""),
                            base_url=rec["baseUrl"],
                            cn_direct=bool(rec.get("cnDirect")),
                            no_card=True,
                            models=qual_mods[:6],
                            dedup_key=f"fast:provider:{pid}",
                            notify_desktop=True,
                        )
                        if evt:
                            new_events.append(evt)
                state["fastProviders"] = sorted(known_provs | set(discovered_provs.keys()))

        state["fastBaselineReady"] = True
        state["lastFastRunAt"] = now_iso
        state["lastFastRunTs"] = time.time()
        state["totalFastRuns"] = int(state.get("totalFastRuns") or 0) + 1
        state["totalHits304"] = int(state.get("totalHits304") or 0) + hits_304
        state["fastModels"] = fast_models_state
        state["sources"] = src_meta
        _save_state(state)

        summary = {
            "ok": ok_count > 0,
            "track": "fast",
            "scannedAt": now_iso,
            "durationMs": int((time.time() - t0) * 1000),
            "okSources": ok_count,
            "totalSources": len(FAST_SOURCES),
            "hits304": hits_304,
            "changedSources": changed_sources,
            "baselineSeeded": is_baseline_seed,
            "newEventsCount": len(new_events),
            "newEvents": new_events,
        }
        _broadcast_sse("cycle_complete", summary)
        return summary
    finally:
        _FAST_LOCK.release()


# ─────────────────────────────────────────────────────────────────────────────
# Track 2: Community Intelligence Track (HN / GitHub / V2EX / NodeSeek / Dev.to / Lobsters)
# ─────────────────────────────────────────────────────────────────────────────

_ALREADY_MONITORED_REPOS: frozenset[str] = frozenset({
    "mvalentsev/awesome-free-ai-coding",
    "open-free-llm-api/awesome-freellm-apis",
    "clawlabsai/free-ai-models",
    "diankourenxia/tokenspring",
})


def _strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", str(text or ""))
    clean = html.unescape(clean)
    return re.sub(r"\s+", " ", clean).strip()


def _parse_community_source(src: dict[str, str], bodies: list[str]) -> list[dict[str, Any]]:
    sid = src["id"]
    sname = src["name"]
    region = src.get("region", "global")
    items: list[dict[str, Any]] = []

    if sid in ("hn_algolia", "hn_editors"):
        seen_ids: set[str] = set()
        for body in bodies:
            try:
                obj = json.loads(body)
            except Exception:
                continue
            for h in obj.get("hits") or []:
                oid = str(h.get("objectID") or "").strip()
                if not oid or oid in seen_ids:
                    continue
                seen_ids.add(oid)
                title = str(h.get("title") or "").strip()
                story_url = str(h.get("url") or f"https://news.ycombinator.com/item?id={oid}").strip()
                text = _strip_html(str(h.get("story_text") or ""))[:500]
                if title:
                    items.append({
                        "uid": f"hn:{oid}",
                        "sourceId": sid,
                        "sourceName": sname,
                        "region": region,
                        "title": title,
                        "text": text,
                        "url": story_url,
                        "discussUrl": f"https://news.ycombinator.com/item?id={oid}",
                        "publishedAt": str(h.get("created_at") or ""),
                        "points": int(h.get("points") or 0),
                    })

    elif sid == "github_search":
        for body in bodies:
            try:
                obj = json.loads(body)
            except Exception:
                continue
            for r in obj.get("items") or []:
                full_name = str(r.get("full_name") or "").strip()
                if not full_name or full_name.lower() in _ALREADY_MONITORED_REPOS:
                    continue
                desc = str(r.get("description") or "").strip()
                homepage = str(r.get("homepage") or "").strip()
                html_url = str(r.get("html_url") or "").strip()
                topics = " ".join(r.get("topics") or [])
                items.append({
                    "uid": f"gh:{full_name.lower()}",
                    "sourceId": sid,
                    "sourceName": sname,
                    "region": region,
                    "title": f"{full_name}: {desc}"[:180],
                    "text": f"Stars={r.get('stargazers_count', 0)} Topics={topics} Homepage={homepage} {desc}"[:500],
                    "url": homepage if homepage.startswith("http") else html_url,
                    "discussUrl": html_url,
                    "publishedAt": str(r.get("pushed_at") or r.get("updated_at") or ""),
                    "points": int(r.get("stargazers_count") or 0),
                })

    elif sid == "v2ex_cn":
        seen_ids = set()
        for body in bodies:
            try:
                arr = json.loads(body)
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            for t in arr:
                tid = str(t.get("id") or "").strip()
                if not tid or tid in seen_ids:
                    continue
                seen_ids.add(tid)
                title = str(t.get("title") or "").strip()
                content = _strip_html(str(t.get("content") or ""))[:500]
                turl = str(t.get("url") or f"https://www.v2ex.com/t/{tid}").strip()
                if title:
                    items.append({
                        "uid": f"v2ex:{tid}",
                        "sourceId": sid,
                        "sourceName": sname,
                        "region": "cn",
                        "title": title,
                        "text": content,
                        "url": turl,
                        "discussUrl": turl,
                        "publishedAt": "",
                        "points": int(t.get("replies") or 0),
                    })

    elif sid == "nodeseek_rss":
        for body in bodies:
            try:
                root = ET.fromstring(body)
            except Exception:
                continue
            for node in root.findall(".//item")[:45]:
                title = _strip_html(node.findtext("title") or "")
                link = (node.findtext("link") or "").strip()
                guid = (node.findtext("guid") or link or title).strip()
                desc = _strip_html(node.findtext("description") or "")[:500]
                pub = (node.findtext("pubDate") or "").strip()
                if title and link:
                    items.append({
                        "uid": f"nodeseek:{guid[-48:]}",
                        "sourceId": sid,
                        "sourceName": sname,
                        "region": "cn",
                        "title": title,
                        "text": desc,
                        "url": link,
                        "discussUrl": link,
                        "publishedAt": pub,
                        "points": 0,
                    })

    elif sid == "devto_llm":
        for body in bodies:
            try:
                arr = json.loads(body)
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            for a in arr:
                aid = str(a.get("id") or "").strip()
                title = str(a.get("title") or "").strip()
                if not aid or not title:
                    continue
                items.append({
                    "uid": f"devto:{aid}",
                    "sourceId": sid,
                    "sourceName": sname,
                    "region": region,
                    "title": title,
                    "text": str(a.get("description") or "")[:400],
                    "url": str(a.get("url") or "").strip(),
                    "discussUrl": str(a.get("url") or "").strip(),
                    "publishedAt": str(a.get("published_at") or ""),
                    "points": int(a.get("positive_reactions_count") or 0),
                })

    elif sid == "lobsters_ai":
        for body in bodies:
            try:
                arr = json.loads(body)
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            for s in arr[:25]:
                sid_s = str(s.get("short_id") or "").strip()
                title = str(s.get("title") or "").strip()
                if not sid_s or not title:
                    continue
                items.append({
                    "uid": f"lobsters:{sid_s}",
                    "sourceId": sid,
                    "sourceName": sname,
                    "region": region,
                    "title": title,
                    "text": _strip_html(str(s.get("description") or ""))[:400],
                    "url": str(s.get("url") or s.get("comments_url") or "").strip(),
                    "discussUrl": str(s.get("comments_url") or "").strip(),
                    "publishedAt": str(s.get("created_at") or ""),
                    "points": int(s.get("score") or 0),
                })

    return items


def _prefilter_community_item(item: dict[str, Any]) -> tuple[bool, int, str, str]:
    """Stage-1 deterministic filter: bilingual Free API OR AI Editor Free Quota pre-filter.
    Returns `(keep, heuristic_score, base_url_hint, category)` where category is `"api"` or `"editor"`.
    """
    blob = f"{item.get('title', '')} {item.get('text', '')}"
    if _SPAM_OR_NOISE_RE.search(blob):
        return False, 0, "", ""

    clean_blob = _FALSE_FREE_RE.sub(" ", blob)
    if not _FREE_SIGNAL_RE.search(clean_blob):
        return False, 0, "", ""

    is_editor = bool(_EDITOR_NAME_RE.search(clean_blob))
    is_ai_api = bool(_AI_SIGNAL_RE.search(clean_blob) and _API_ACTION_RE.search(clean_blob))

    if not is_ai_api and not (is_editor and (_EDITOR_FREE_OFFER_RE.search(clean_blob) or _FREE_SIGNAL_RE.search(clean_blob))):
        return False, 0, "", ""

    # Prefer "editor" category when the post is primarily about an AI IDE / coding editor free quota
    m_base = _BASE_URL_HINT_RE.search(blob)
    base_hint = m_base.group(0) if m_base else ""
    category = "editor" if (is_editor and not base_hint) else "api"

    score = 64 if category == "editor" else 62
    if category == "editor" and _EDITOR_FREE_OFFER_RE.search(clean_blob):
        score += 12
    elif re.search(r"(openai|v1/|free[\s-]api|免费\s*api|百万\s*token|送.*token|free[\s-]credit|keyless|公益)", clean_blob, re.IGNORECASE):
        score += 12
    if re.search(r"(deepseek|qwen|glm|claude|gemini|kimi|minimax|nemotron|gemma|sonnet|opus)", clean_blob, re.IGNORECASE):
        score += 8
    if int(item.get("points") or 0) >= 15:
        score += 6
    if item.get("region") == "cn":
        score += 4
    if base_hint:
        score += 6
    return True, min(92, score), base_hint, category


def _probe_base_url_alive(base_url: str, timeout: int = 5) -> bool | None:
    b = str(base_url or "").strip().rstrip("/")
    if not b.startswith(("http://", "https://")):
        return None
    test_url = f"{b}/models" if not b.endswith("/models") else b
    req = urllib.request.Request(test_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    opener = gateway_engine._opener_for_url(test_url)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200)) in (200, 401, 403)
    except urllib.error.HTTPError as he:
        # 401/403 means a real OpenAI-compatible API endpoint is alive & expecting an API key
        return int(he.code) in (401, 403)
    except Exception:
        return False


def _extract_json_payload(text: str) -> Any:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    try:
        return json.loads(raw)
    except Exception:
        pass
    m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", raw)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            return None
    return None


def _ai_extract_community_leads(candidates: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Stage-2 zero-cost AI extraction via local `auto:free` (low priority, strictly $0)."""
    if not candidates:
        return {}
    compact = []
    for idx, c in enumerate(candidates):
        compact.append({
            "index": idx,
            "source": c["sourceName"],
            "title": c["title"][:160],
            "url": c["url"][:200],
            "snippet": c["text"][:320],
        })
    sys_prompt = (
        "你是免费大模型与 AI 编程编辑器额度情报审查官。审查给定列表，严格判断每条是否是以下两类之一：\n"
        "1) category=\"api\"：真实可用、合规的免费 LLM API 额度 / 新免费模型 / 免绑卡注册送 Token / 公益 OpenAI 兼容接口；\n"
        "2) category=\"editor\"：主流或新出的 AI 编辑器 / 编程助手（如 Cursor / Windsurf / Trae / Kiro / Zed / Cline / Roo Code / Kilo Code / OpenCode / GitHub Copilot / Qoder / CodeBuddy / 通义灵码 等）官方推出的免费额度、限时免费旗舰模型、免费 Pro 试用或免费赠送积分活动。\n"
        "严格拒绝：普通软件 bug 修复更新、纯讨论帖、付费广告、盗号/拼车/破解 Key、逆向抓包/反代工具（如 *2api / 无限续杯）、纯本地部署教程、或明确要绑卡付费才能用的项目。\n"
        "只输出合法 JSON 对象：{\"leads\": [{\"index\": 0, \"isRealFreeApi\": true/false, \"category\": \"api或editor\", \"providerName\": \"平台或编辑器名\", "
        "\"officialUrl\": \"官方链接或原链\", \"baseUrl\": \"仅限api类且正文提及/v1地址否则空字符串\", \"quotaSummary\": \"25字内中文额度摘要\", "
        "\"estTokensLabel\": \"换算后的直观Token量如≈250万 Tok或空字符串\", \"models\": [\"代表模型\"], \"noCard\": true/false, \"cnDirect\": true/false, \"confidence\": 0-100, \"reason\": \"15字内判定理由\"}]}。"
    )
    user_prompt = "待审查线索：\n" + json.dumps(compact, ensure_ascii=False)
    try:
        st, resp = gateway_engine.route_chat_completion(
            {
                "model": "auto:daily-free",
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.0,
                "max_tokens": 900,
            },
            source_tag="sniffer",
            priority="low",
        )
        if st != 200 or not isinstance(resp, dict):
            return {}
        content = ""
        choices = resp.get("choices") or []
        if choices and isinstance(choices[0], dict):
            content = str((choices[0].get("message") or {}).get("content") or "")
        parsed = _extract_json_payload(content)
        arr = parsed.get("leads") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        out: dict[int, dict[str, Any]] = {}
        for row in arr or []:
            if isinstance(row, dict) and isinstance(row.get("index"), int):
                out[row["index"]] = row
        return out
    except Exception:
        return {}


def _try_auto_enroll_keyless_lead(
    *,
    provider_name: str,
    base_url: str,
    official_url: str,
    summary: str,
    models: list[str] | None = None,
    cn_direct: bool = False,
) -> str:
    """Safely verify whether a sniffed OpenAI-compatible /v1 endpoint truly works keyless & passes quality probe."""
    burl = str(base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(burl)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or host in ("localhost", "127.0.0.1", "0.0.0.0") or host.startswith("192.168.") or host.startswith("10."):
        return ""
    slug = re.sub(r"[^a-z0-9-]+", "-", (provider_name or host.split(".")[0]).lower()).strip("-")[:32]
    if not slug or pool_store.is_retired_or_paid_provider(slug):
        return ""
    existing_pids = {str(a.get("providerId") or "") for a in pool_store.load_pool_raw().get("accounts") or []}
    if slug in existing_pids:
        return ""

    # 1) Try keyless GET /models to discover real live model IDs
    cand_models: list[str] = []
    try:
        mres = _fetch_conditional(f"{burl}/models", force=True, timeout=8)
        if mres.get("ok") and mres.get("body"):
            payload = json.loads(mres["body"])
            arr = payload.get("data") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
            for item in arr or []:
                mid = str(item.get("id") if isinstance(item, dict) else item).strip()
                if mid and model_quality.is_model_allowed(mid, provider_id=slug, min_tier="A"):
                    cand_models.append(mid)
    except Exception:
        pass
    for m in models or []:
        ms = str(m).strip()
        if ms and ms not in cand_models and model_quality.is_model_allowed(ms, provider_id=slug, min_tier="A"):
            cand_models.append(ms)
    if not cand_models:
        return ""

    # 2) Probe top 2 models keyless with quality gate
    verified: list[str] = []
    for mid in cand_models[:2]:
        try:
            ok, st_code, _, _ = discovery_engine._probe_single_model(burl, "no-key", mid, is_keyless=True)
            if ok and st_code == 200:
                verified.append(mid)
        except Exception:
            continue
    if not verified:
        return ""

    plugin_obj = discovery_engine._build_plugin_dict({
        "providerId": slug,
        "name": provider_name or slug,
        "baseUrl": burl,
        "portalUrl": official_url or burl,
        "quota": summary or "全网实时嗅探 · 实测免 Key 免费通道",
        "cnDirect": bool(cn_direct),
        "isKeyless": True,
        "noCard": True,
        "models": verified + [m for m in cand_models[:8] if m not in verified],
        "envKeys": [],
    })
    pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = pool_store.CUSTOM_PROVIDERS_DIR / f"sniff-{slug}.json"
    out_path.write_text(json.dumps(plugin_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pool_store.reload_custom_provider_presets()
    pool_store.upsert_account({
        "providerId": slug,
        "alias": f"{provider_name or slug}（嗅探免Key）",
        "apiKey": "no-key",
        "keySource": "anonymous",
        "defaultModel": verified[0],
        "models": verified + [m for m in cand_models[:8] if m not in verified],
        "inPool": True,
        "enabled": True,
        "lastStatus": "healthy",
    })
    return slug


def run_community_track(*, force: bool = False, use_ai: bool | None = None) -> dict[str, Any]:
    """Run one community-intelligence sweep across 6 verified feeds with optional `auto:free` AI denoising."""
    if not _COMM_LOCK.acquire(blocking=False):
        return {"ok": True, "busy": True, "track": "community", "message": "社区情报嗅探正在运行中"}

    t0 = time.time()
    try:
        settings = pool_store.load_settings()
        if use_ai is None:
            use_ai = bool(settings.get("snifferAiExtractEnabled", True))

        state = _load_state()
        src_meta = state["sources"]
        seen_ids = set(state.get("seenCommunityIds") or [])

        def _fetch_one(src: dict[str, str]) -> dict[str, Any]:
            prev = src_meta.get(src["id"]) or {}
            r1 = _fetch_conditional(
                src["url"],
                etag=str(prev.get("etag") or ""),
                last_modified=str(prev.get("lastModified") or ""),
                force=force,
                timeout=11,
            )
            bodies: list[str] = []
            if r1.get("ok") and not r1.get("notModified") and r1.get("body"):
                bodies.append(r1["body"])
            if src.get("extraUrl") and (force or not r1.get("notModified")):
                r2 = _fetch_conditional(src["extraUrl"], force=True, timeout=11)
                if r2.get("ok") and r2.get("body"):
                    bodies.append(r2["body"])
            return {"primary": r1, "bodies": bodies}

        results: dict[str, dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            fmap = {ex.submit(_fetch_one, s): s for s in COMMUNITY_SOURCES}
            for fut in concurrent.futures.as_completed(fmap):
                src = fmap[fut]
                try:
                    results[src["id"]] = fut.result()
                except Exception as exc:
                    results[src["id"]] = {"primary": {"ok": False, "status": 0, "error": str(exc)[:120]}, "bodies": []}

        now_iso = pool_store.iso_now()
        ok_count = 0
        hits_304 = 0
        total_scanned = 0
        prefiltered: list[dict[str, Any]] = []
        newly_seen_uids: list[str] = []

        for src in COMMUNITY_SOURCES:
            sid = src["id"]
            pack = results.get(sid) or {}
            r1 = pack.get("primary") or {}
            bodies = pack.get("bodies") or []
            prev = dict(src_meta.get(sid) or {})
            prev.update({
                "id": sid,
                "name": src["name"],
                "track": "community",
                "region": src.get("region", "global"),
                "lastCheckedAt": now_iso,
                "lastStatus": int(r1.get("status") or 0),
                "latencyMs": int(r1.get("latencyMs") or 0),
                "lastError": str(r1.get("error") or ""),
            })
            if r1.get("ok"):
                ok_count += 1
                prev["etag"] = str(r1.get("etag") or prev.get("etag") or "")
                prev["lastModified"] = str(r1.get("lastModified") or prev.get("lastModified") or "")
                if r1.get("notModified"):
                    hits_304 += 1
                    prev["hitCount304"] = int(prev.get("hitCount304") or 0) + 1
                else:
                    prev["hitCount200"] = int(prev.get("hitCount200") or 0) + 1
                    prev["lastChangedAt"] = now_iso
                    parsed = _parse_community_source(src, bodies)
                    prev["itemCount"] = len(parsed)
                    total_scanned += len(parsed)
                    for item in parsed:
                        uid = item["uid"]
                        if uid in seen_ids:
                            continue
                        seen_ids.add(uid)
                        newly_seen_uids.append(uid)
                        keep, hscore, base_hint, cat_kind = _prefilter_community_item(item)
                        if keep:
                            item["heuristicScore"] = hscore
                            item["baseUrlHint"] = base_hint
                            item["leadCategory"] = cat_kind
                            prefiltered.append(item)
            src_meta[sid] = prev

        # Sort pre-filtered candidates by heuristic score and run Stage-2 `auto:fast` ($0) AI extraction on top 6
        prefiltered.sort(key=lambda x: (-x["heuristicScore"], -x.get("points", 0)))
        top_cands = prefiltered[:6]
        ai_map = _ai_extract_community_leads(top_cands) if (use_ai and top_cands) else {}
        ai_used = bool(ai_map)

        new_events: list[dict[str, Any]] = []
        pool_pids = {str(a.get("providerId") or "") for a in (pool_store.load_pool_raw().get("accounts") or []) if a.get("enabled")}

        for idx, item in enumerate(top_cands):
            ai = ai_map.get(idx)
            lead_cat = str(item.get("leadCategory") or "api")
            if ai is not None:
                if not ai.get("isRealFreeApi"):
                    continue
                conf = int(ai.get("confidence") or 0)
                if conf < 55:
                    continue
                if str(ai.get("category") or "").strip().lower() in ("api", "editor"):
                    lead_cat = str(ai.get("category")).strip().lower()
                pname = str(ai.get("providerName") or "").strip()
                pid_guess = discovery_engine._canonical_pid(pname, pname) if pname else ""
                if lead_cat == "api" and pid_guess and (pid_guess in discovery_engine.EXCLUDED_OPPORTUNITY_IDS or pool_store.is_retired_or_paid_provider(pid_guess)):
                    continue
                burl = "" if lead_cat == "editor" else str(ai.get("baseUrl") or item.get("baseUrlHint") or "").strip().rstrip("/")
                official_url = str(ai.get("officialUrl") or item["url"]).strip()
                qsum = str(ai.get("quotaSummary") or "").strip()
                reason = str(ai.get("reason") or "").strip()
                summary_txt = f"{qsum}" + (f"（{reason}）" if reason and reason not in qsum else "")
                if not summary_txt:
                    summary_txt = item["title"]
                mods = [str(m).strip() for m in (ai.get("models") or []) if str(m).strip()][:6]
                cn_dir = bool(ai.get("cnDirect")) or item.get("region") == "cn"
                no_card = bool(ai.get("noCard", True))
                ai_tok_lbl = str(ai.get("estTokensLabel") or "").strip()
                final_score = max(55, min(98, conf))
                ai_ok = True
            else:
                # Deterministic heuristic fallback if AI extraction skipped or unavailable
                pname = ""
                pid_guess = ""
                burl = "" if lead_cat == "editor" else str(item.get("baseUrlHint") or "").strip().rstrip("/")
                official_url = item["url"]
                summary_txt = (item["text"][:180] or item["title"])
                mods = []
                cn_dir = item.get("region") == "cn"
                no_card = True
                ai_tok_lbl = ""
                final_score = int(item["heuristicScore"])
                ai_ok = False

            ep_alive = _probe_base_url_alive(burl) if burl else None
            if ep_alive is True:
                final_score = min(98, final_score + 6)

            already_in_pool = bool(lead_cat == "api" and pid_guess and pid_guess in pool_pids)
            auto_enrolled_pid = ""
            if (
                lead_cat == "api"
                and ai_ok
                and ep_alive is True
                and burl
                and final_score >= 78
                and not already_in_pool
                and bool(settings.get("discoveryAutoEnrollKeyless", True))
            ):
                auto_enrolled_pid = _try_auto_enroll_keyless_lead(
                    provider_name=pname or (urllib.parse.urlparse(burl).hostname or "sniff"),
                    base_url=burl,
                    official_url=official_url,
                    summary=summary_txt,
                    models=mods,
                    cn_direct=cn_dir,
                )
                if auto_enrolled_pid:
                    pool_pids.add(auto_enrolled_pid)

            title_txt = (
                f"[{item['sourceName']}] {pname}：{item['title'][:80]}"
                if pname and pname.lower() not in item["title"].lower()
                else f"[{item['sourceName']}] {item['title'][:96]}"
            )
            evt_kind = "keyless_enrolled" if auto_enrolled_pid else ("editor_quota" if lead_cat == "editor" else "community_lead")
            evt = record_event(
                kind=evt_kind,
                track="community",
                title=(f"免 Key 渠道自动入池：{pname or auto_enrolled_pid}" if auto_enrolled_pid else title_txt),
                summary=(f"{summary_txt} · 已实测免密通过质检并加入 auto:free" if auto_enrolled_pid else (summary_txt + (" · 已有同平台在池" if already_in_pool else ""))),
                source_id=item["sourceId"],
                source_name=item["sourceName"],
                score=(max(final_score, 90) if auto_enrolled_pid else final_score),
                provider_id=(auto_enrolled_pid or (pid_guess if lead_cat == "api" and pid_guess and pid_guess not in pool_pids else "")),
                provider_name=pname,
                url=official_url,
                base_url=burl,
                cn_direct=cn_dir,
                no_card=no_card,
                ai_verified=ai_ok,
                endpoint_alive=ep_alive,
                models=mods,
                est_tokens_label=ai_tok_lbl,
                dedup_key=f"comm:{item['uid']}",
                notify_desktop=True,
            )
            if evt:
                new_events.append(evt)
                if evt_kind == "editor_quota" and ai_ok and final_score >= 82 and int(evt.get("estTokens") or 0) > 0:
                    try:
                        import agent_quotas as _aq
                        _aq.enroll_from_sniffer_event(evt)
                    except Exception:
                        pass

        state["seenCommunityIds"] = (list(state.get("seenCommunityIds") or []) + newly_seen_uids)[-MAX_SEEN_COMMUNITY_IDS:]
        state["lastCommunityRunAt"] = now_iso
        state["lastCommunityRunTs"] = time.time()
        state["totalCommunityRuns"] = int(state.get("totalCommunityRuns") or 0) + 1
        state["totalHits304"] = int(state.get("totalHits304") or 0) + hits_304
        state["sources"] = src_meta
        _save_state(state)

        summary = {
            "ok": ok_count > 0,
            "track": "community",
            "scannedAt": now_iso,
            "durationMs": int((time.time() - t0) * 1000),
            "okSources": ok_count,
            "totalSources": len(COMMUNITY_SOURCES),
            "hits304": hits_304,
            "scannedPosts": total_scanned,
            "prefilteredCount": len(prefiltered),
            "aiExtracted": ai_used,
            "newEventsCount": len(new_events),
            "newEvents": new_events,
        }
        _broadcast_sse("cycle_complete", summary)
        return summary
    finally:
        _COMM_LOCK.release()


# ─────────────────────────────────────────────────────────────────────────────
# Track 3: Official AI Editor & Coding Agent Free Quota Sniffer (Atom/RSS/HTML)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_editor_source(src: dict[str, str], body: str) -> list[dict[str, Any]]:
    sid = src["id"]
    editor = src["editor"]
    fmt = src.get("format", "atom")
    home_url = src.get("homeUrl") or src["url"]
    items: list[dict[str, Any]] = []

    if fmt == "atom":
        try:
            root = ET.fromstring(body)
        except Exception:
            return []
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = root.findall("a:entry", ns) or root.findall("entry")
        for node in entries[:8]:
            eid = (node.findtext("a:id", default="", namespaces=ns) or node.findtext("id") or "").strip()
            title = _strip_html(node.findtext("a:title", default="", namespaces=ns) or node.findtext("title") or "")
            content = _strip_html(node.findtext("a:content", default="", namespaces=ns) or node.findtext("content") or "")[:900]
            link_el = node.find("a:link", ns)
            if link_el is None:
                link_el = node.find("link")
            link = (link_el.attrib.get("href") if link_el is not None else "") or home_url
            updated = (node.findtext("a:updated", default="", namespaces=ns) or node.findtext("updated") or "").strip()
            if title:
                items.append({
                    "uid": f"ed:{sid}:{(eid or title)[-60:]}",
                    "sourceId": sid,
                    "sourceName": src["name"],
                    "editor": editor,
                    "title": f"{editor} {title}",
                    "text": content,
                    "url": link.strip(),
                    "publishedAt": updated,
                })

    elif fmt == "rss":
        try:
            root = ET.fromstring(body)
        except Exception:
            return []
        for node in root.findall(".//item")[:15]:
            title = _strip_html(node.findtext("title") or "")
            link = (node.findtext("link") or home_url).strip()
            guid = (node.findtext("guid") or link or title).strip()
            desc = _strip_html(node.findtext("description") or "")[:900]
            pub = (node.findtext("pubDate") or "").strip()
            if title:
                items.append({
                    "uid": f"ed:{sid}:{guid[-60:]}",
                    "sourceId": sid,
                    "sourceName": src["name"],
                    "editor": editor,
                    "title": f"{editor}: {title}",
                    "text": desc,
                    "url": link,
                    "publishedAt": pub,
                })

    elif fmt == "html":
        # Extract top changelog sections (<h1/h2/h3> + following text window) cleanly with stdlib regex
        cleaned_html = re.sub(r"<(script|style|nav|footer)[^>]*>[\s\S]*?</\1>", " ", body[:180000], flags=re.I)
        matches = list(re.finditer(r"<h[123][^>]*>([\s\S]*?)</h[123]>", cleaned_html, flags=re.I))
        seen_titles: set[str] = set()
        for i, m in enumerate(matches[:28]):
            h_txt = _strip_html(m.group(1)).lstrip("# ").strip()
            if len(h_txt) < 6 or len(h_txt) > 130:
                continue
            low_h = h_txt.lower()
            if low_h in ("changelog", "documentation index", "on this page", "releases", "accounts", "security", "before you upgrade") or low_h in seen_titles:
                continue
            seen_titles.add(low_h)
            seg_end = matches[i + 1].start() if (i + 1 < len(matches)) else min(len(cleaned_html), m.end() + 1800)
            snippet = _strip_html(cleaned_html[m.end():min(seg_end, m.end() + 1800)])[:700]
            items.append({
                "uid": f"ed:{sid}:{re.sub(r'[^a-z0-9]+', '-', low_h)[:56]}",
                "sourceId": sid,
                "sourceName": src["name"],
                "editor": editor,
                "title": f"{editor}: {h_txt}",
                "text": snippet,
                "url": home_url,
                "publishedAt": "",
            })
            if len(items) >= 12:
                break

    return items


def _prefilter_editor_item(item: dict[str, Any]) -> tuple[bool, int]:
    """Strict filter for official editor releases/changelogs: only pass genuine free-model/credit/tier announcements."""
    blob = f"{item.get('title', '')} {item.get('text', '')}"
    if _SPAM_OR_NOISE_RE.search(blob):
        return False, 0
    clean = _FALSE_FREE_RE.sub(" ", blob)
    if not _EDITOR_FREE_OFFER_RE.search(clean):
        return False, 0
    score = 74
    if re.search(r"(claude|sonnet|opus|gemini|deepseek|qwen|glm|gpt-5|gpt-4|stealth|unlimited|bonus\s+credit|free\s+tier|0\s*credit|0x|免费额度|限时免费)", clean, re.IGNORECASE):
        score += 10
    if re.search(r"(free\s+model|free\s+credit|free\s+tier|free\s+trial|0\s*credit|stealth\s+model|免费开放)", clean, re.IGNORECASE):
        score += 6
    return True, min(94, score)


def run_editor_track(*, force: bool = False, use_ai: bool | None = None) -> dict[str, Any]:
    """Monitor 10 official AI Editor / Coding Agent release & changelog feeds for free quotas & free models."""
    if not _EDITOR_LOCK.acquire(blocking=False):
        return {"ok": True, "busy": True, "track": "editors", "message": "编辑器免费额度嗅探正在运行中"}

    t0 = time.time()
    try:
        settings = pool_store.load_settings()
        if use_ai is None:
            use_ai = bool(settings.get("snifferAiExtractEnabled", True))

        state = _load_state()
        src_meta = state["sources"]
        seen_ids = set(state.get("seenEditorIds") or [])

        fetched: dict[str, dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            fmap = {}
            for src in EDITOR_SOURCES:
                prev = src_meta.get(src["id"]) or {}
                fmap[
                    ex.submit(
                        _fetch_conditional,
                        src["url"],
                        etag=str(prev.get("etag") or ""),
                        last_modified=str(prev.get("lastModified") or ""),
                        force=force,
                        timeout=11,
                    )
                ] = src
            for fut in concurrent.futures.as_completed(fmap):
                src = fmap[fut]
                try:
                    fetched[src["id"]] = fut.result()
                except Exception as exc:
                    fetched[src["id"]] = {"ok": False, "status": 0, "notModified": False, "body": "", "error": str(exc)[:120]}

        now_iso = pool_store.iso_now()
        ok_count = 0
        hits_304 = 0
        total_scanned = 0
        prefiltered: list[dict[str, Any]] = []
        newly_seen_uids: list[str] = []

        for src in EDITOR_SOURCES:
            sid = src["id"]
            res = fetched.get(sid) or {}
            prev = dict(src_meta.get(sid) or {})
            prev.update({
                "id": sid,
                "name": src["name"],
                "track": "editor",
                "lastCheckedAt": now_iso,
                "lastStatus": int(res.get("status") or 0),
                "latencyMs": int(res.get("latencyMs") or 0),
                "lastError": str(res.get("error") or ""),
            })
            if res.get("ok"):
                ok_count += 1
                prev["etag"] = str(res.get("etag") or prev.get("etag") or "")
                prev["lastModified"] = str(res.get("lastModified") or prev.get("lastModified") or "")
                if res.get("notModified"):
                    hits_304 += 1
                    prev["hitCount304"] = int(prev.get("hitCount304") or 0) + 1
                else:
                    prev["hitCount200"] = int(prev.get("hitCount200") or 0) + 1
                    prev["lastChangedAt"] = now_iso
                    parsed = _parse_editor_source(src, str(res.get("body") or ""))
                    prev["itemCount"] = len(parsed)
                    total_scanned += len(parsed)
                    for item in parsed:
                        uid = item["uid"]
                        if uid in seen_ids:
                            continue
                        seen_ids.add(uid)
                        newly_seen_uids.append(uid)
                        keep, hscore = _prefilter_editor_item(item)
                        if keep:
                            item["heuristicScore"] = hscore
                            prefiltered.append(item)
            src_meta[sid] = prev

        prefiltered.sort(key=lambda x: -x["heuristicScore"])
        top_cands = prefiltered[:6]
        ai_map = _ai_extract_community_leads(top_cands) if (use_ai and top_cands) else {}
        ai_used = bool(ai_map)

        new_events: list[dict[str, Any]] = []
        for idx, item in enumerate(top_cands):
            ai = ai_map.get(idx)
            if ai is not None:
                if not ai.get("isRealFreeApi"):
                    continue
                conf = int(ai.get("confidence") or 0)
                if conf < 60:
                    continue
                pname = str(ai.get("providerName") or item["editor"]).strip()
                official_url = str(ai.get("officialUrl") or item["url"]).strip()
                qsum = str(ai.get("quotaSummary") or "").strip()
                reason = str(ai.get("reason") or "").strip()
                summary_txt = f"{qsum}" + (f"（{reason}）" if reason and reason not in qsum else "")
                if not summary_txt:
                    summary_txt = item["text"][:160] or item["title"]
                mods = [str(m).strip() for m in (ai.get("models") or []) if str(m).strip()][:6]
                no_card = bool(ai.get("noCard", True))
                cn_dir = bool(ai.get("cnDirect", False))
                ai_tok_lbl = str(ai.get("estTokensLabel") or "").strip()
                final_score = max(60, min(98, conf))
                ai_ok = True
            else:
                pname = item["editor"]
                official_url = item["url"]
                summary_txt = (item["text"][:170] or item["title"])
                mods = []
                no_card = True
                cn_dir = False
                ai_tok_lbl = ""
                final_score = int(item["heuristicScore"])
                ai_ok = False

            evt = record_event(
                kind="editor_quota",
                track="editor",
                title=f"[{item['editor']}] {item['title'].removeprefix(item['editor']).lstrip(': ').strip()[:92]}",
                summary=summary_txt,
                source_id=item["sourceId"],
                source_name=item["sourceName"],
                score=final_score,
                provider_id="",
                provider_name=pname,
                url=official_url,
                base_url="",
                cn_direct=cn_dir,
                no_card=no_card,
                ai_verified=ai_ok,
                endpoint_alive=None,
                models=mods,
                est_tokens_label=ai_tok_lbl,
                dedup_key=item["uid"],
                notify_desktop=True,
            )
            if evt:
                new_events.append(evt)
                if ai_ok and final_score >= 82 and int(evt.get("estTokens") or 0) > 0:
                    try:
                        import agent_quotas as _aq
                        _aq.enroll_from_sniffer_event(evt)
                    except Exception:
                        pass

        state["seenEditorIds"] = (list(state.get("seenEditorIds") or []) + newly_seen_uids)[-MAX_SEEN_COMMUNITY_IDS:]
        state["lastEditorRunAt"] = now_iso
        state["lastEditorRunTs"] = time.time()
        state["totalEditorRuns"] = int(state.get("totalEditorRuns") or 0) + 1
        state["totalHits304"] = int(state.get("totalHits304") or 0) + hits_304
        state["sources"] = src_meta
        _save_state(state)

        summary = {
            "ok": ok_count > 0,
            "track": "editors",
            "scannedAt": now_iso,
            "durationMs": int((time.time() - t0) * 1000),
            "okSources": ok_count,
            "totalSources": len(EDITOR_SOURCES),
            "hits304": hits_304,
            "scannedPosts": total_scanned,
            "prefilteredCount": len(prefiltered),
            "aiExtracted": ai_used,
            "newEventsCount": len(new_events),
            "newEvents": new_events,
        }
        _broadcast_sse("cycle_complete", summary)
        return summary
    finally:
        _EDITOR_LOCK.release()


def run_sniffer_now(*, track: str = "all", force: bool = True, use_ai: bool | None = None) -> dict[str, Any]:
    t = str(track or "all").strip().lower()
    out: dict[str, Any] = {"ok": True, "track": t}
    if t in ("fast", "all"):
        out["fast"] = run_fast_track(force=force, probe_new=True)
    if t in ("community", "all"):
        out["community"] = run_community_track(force=force, use_ai=use_ai)
    if t in ("editors", "editor", "all"):
        out["editors"] = run_editor_track(force=force, use_ai=use_ai)
    out["status"] = get_sniffer_status()
    return out


def maybe_run_scheduled_sniff() -> dict[str, Any]:
    """Called every 60s by the gateway background sniffer thread. Respects fast/community/editor intervals."""
    settings = pool_store.load_settings()
    if not settings.get("snifferEnabled", True):
        return {"ok": True, "skipped": True, "reason": "disabled"}

    now_ts = time.time()
    state = _load_state()
    fast_due_sec = max(180, int(settings.get("snifferFastIntervalMin") or 10) * 60)
    comm_due_sec = max(300, int(settings.get("snifferCommunityIntervalMin") or 20) * 60)

    ran: dict[str, Any] = {"ok": True, "skipped": True}
    if (now_ts - float(state.get("lastFastRunTs") or 0.0)) >= fast_due_sec:
        ran["fast"] = run_fast_track(force=False, probe_new=True)
        ran["skipped"] = False
    if (now_ts - float(state.get("lastCommunityRunTs") or 0.0)) >= comm_due_sec:
        ran["community"] = run_community_track(force=False)
        ran["skipped"] = False
    if (now_ts - float(state.get("lastEditorRunTs") or 0.0)) >= comm_due_sec:
        ran["editors"] = run_editor_track(force=False)
        ran["skipped"] = False
    return ran


# ─────────────────────────────────────────────────────────────────────────────
# Status, Summary & User Actions
# ─────────────────────────────────────────────────────────────────────────────

def get_sniffer_summary() -> dict[str, Any]:
    """Compact snapshot embedded in `/api/bootstrap` for Web UI & macOS menu bar."""
    settings = pool_store.load_settings()
    st = _load_state()
    doc = _load_events_doc()
    items = [e for e in (doc.get("items") or []) if e.get("status") != "dismissed"]
    unread = sum(1 for e in items if not e.get("read"))
    high_val = sum(1 for e in items if int(e.get("score") or 0) >= int(settings.get("snifferMinNotifyScore") or 72))
    latest = items[-1] if items else None
    src_vals = list((st.get("sources") or {}).values())
    ok_srcs = sum(1 for s in src_vals if int(s.get("lastStatus") or 0) in (200, 304))
    return {
        "enabled": bool(settings.get("snifferEnabled", True)),
        "fastIntervalMin": int(settings.get("snifferFastIntervalMin") or 10),
        "communityIntervalMin": int(settings.get("snifferCommunityIntervalMin") or 20),
        "desktopNotify": bool(settings.get("snifferDesktopNotify", True)),
        "aiExtractEnabled": bool(settings.get("snifferAiExtractEnabled", True)),
        "lastFastRunAt": st.get("lastFastRunAt") or "",
        "lastCommunityRunAt": st.get("lastCommunityRunAt") or "",
        "lastEditorRunAt": st.get("lastEditorRunAt") or "",
        "totalFastRuns": int(st.get("totalFastRuns") or 0),
        "totalCommunityRuns": int(st.get("totalCommunityRuns") or 0),
        "totalEditorRuns": int(st.get("totalEditorRuns") or 0),
        "totalHits304": int(st.get("totalHits304") or 0),
        "okSources": ok_srcs,
        "totalSources": len(FAST_SOURCES) + len(COMMUNITY_SOURCES) + len(EDITOR_SOURCES),
        "unreadCount": unread,
        "highValueCount": high_val,
        "totalEvents": len(items),
        "sseClients": subscriber_count(),
        "latestEvent": latest,
    }


def get_sniffer_status(*, include_dismissed: bool = False, limit: int = 60) -> dict[str, Any]:
    st = _load_state()
    doc = _load_events_doc()
    items = list(reversed(doc.get("items") or []))
    if not include_dismissed:
        items = [e for e in items if e.get("status") != "dismissed"]
    enriched_items: list[dict[str, Any]] = []
    for e in items[: max(1, min(150, int(limit or 60)))]:
        row = dict(e)
        eligible = bool(row.get("aiVerified")) or row.get("kind") in (
            "editor_quota", "new_provider", "model_enrolled", "keyless_enrolled", "new_model"
        ) or int(row.get("score") or 0) >= 75
        if eligible and not row.get("estTokensLabel"):
            est_cat = "editor" if (row.get("kind") == "editor_quota" or row.get("track") == "editor") else "api"
            est = pool_store.estimate_tokens_from_text(f"{row.get('title', '')} {row.get('summary', '')}", category=est_cat)
            if est["estTokensLabel"]:
                row["estTokens"] = est["estTokens"]
                row["estTokensLabel"] = est["estTokensLabel"]
                row["estTokensBasis"] = est["estTokensBasis"]
        enriched_items.append(row)

    src_map = st.get("sources") or {}
    sources_out: list[dict[str, Any]] = []
    for s in FAST_SOURCES:
        meta = dict(src_map.get(s["id"]) or {})
        sources_out.append({
            "id": s["id"],
            "name": s["name"],
            "track": "fast",
            "lastStatus": int(meta.get("lastStatus") or 0),
            "lastCheckedAt": meta.get("lastCheckedAt") or "",
            "lastChangedAt": meta.get("lastChangedAt") or "",
            "latencyMs": int(meta.get("latencyMs") or 0),
            "itemCount": int(meta.get("itemCount") or 0),
            "hitCount304": int(meta.get("hitCount304") or 0),
            "hitCount200": int(meta.get("hitCount200") or 0),
            "lastError": meta.get("lastError") or "",
        })
    for s in COMMUNITY_SOURCES:
        meta = dict(src_map.get(s["id"]) or {})
        sources_out.append({
            "id": s["id"],
            "name": s["name"],
            "track": "community",
            "region": s.get("region", "global"),
            "lastStatus": int(meta.get("lastStatus") or 0),
            "lastCheckedAt": meta.get("lastCheckedAt") or "",
            "lastChangedAt": meta.get("lastChangedAt") or "",
            "latencyMs": int(meta.get("latencyMs") or 0),
            "itemCount": int(meta.get("itemCount") or 0),
            "hitCount304": int(meta.get("hitCount304") or 0),
            "hitCount200": int(meta.get("hitCount200") or 0),
            "lastError": meta.get("lastError") or "",
        })
    for s in EDITOR_SOURCES:
        meta = dict(src_map.get(s["id"]) or {})
        sources_out.append({
            "id": s["id"],
            "name": s["name"],
            "track": "editor",
            "editor": s.get("editor", ""),
            "lastStatus": int(meta.get("lastStatus") or 0),
            "lastCheckedAt": meta.get("lastCheckedAt") or "",
            "lastChangedAt": meta.get("lastChangedAt") or "",
            "latencyMs": int(meta.get("latencyMs") or 0),
            "itemCount": int(meta.get("itemCount") or 0),
            "hitCount304": int(meta.get("hitCount304") or 0),
            "hitCount200": int(meta.get("hitCount200") or 0),
            "lastError": meta.get("lastError") or "",
        })

    return {
        "ok": True,
        "seq": int(doc.get("seq") or 0),
        "summary": get_sniffer_summary(),
        "sources": sources_out,
        "events": enriched_items,
    }


def apply_event_action(action: str, event_id: str = "") -> dict[str, Any]:
    """Handle UI actions: mark_all_read | read | dismiss | save | activate."""
    act = str(action or "").strip().lower()
    eid = str(event_id or "").strip()
    changed = 0
    activated_res: dict[str, Any] | None = None

    with _STATE_LOCK:
        doc = _load_events_doc()
        items = doc.get("items") or []
        target = next((e for e in items if e.get("id") == eid), None) if eid else None

        if act == "mark_all_read":
            for e in items:
                if not e.get("read"):
                    e["read"] = True
                    changed += 1
        elif target is None:
            return {"ok": False, "error": f"未找到嗅探记录：{eid}"}
        elif act == "read":
            target["read"] = True
            changed = 1
        elif act == "dismiss":
            target["read"] = True
            target["status"] = "dismissed"
            changed = 1
        elif act == "save":
            target["read"] = True
            target["status"] = "saved"
            changed = 1
        elif act == "enroll_agent":
            try:
                import agent_quotas as _aq
                ag_res = _aq.enroll_from_sniffer_event(target)
                activated_res = {"ok": True, "agentQuotas": ag_res}
                target["read"] = True
                target["status"] = "activated"
                changed = 1
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:180]}
        elif act == "activate":
            pid = str(target.get("providerId") or "").strip()
            burl = str(target.get("baseUrl") or "").strip().rstrip("/")
            if pid:
                activated_res = discovery_engine.activate_discovered_provider(pid, enroll_if_keyless=True)
            elif burl:
                slug_base = re.sub(r"[^a-z0-9-]+", "-", (target.get("providerName") or urllib.parse.urlparse(burl).hostname or "sniff").lower()).strip("-")[:36] or "sniff-lead"
                plugin_obj = discovery_engine._build_plugin_dict({
                    "providerId": slug_base,
                    "name": target.get("providerName") or slug_base,
                    "baseUrl": burl,
                    "portalUrl": target.get("url") or "",
                    "quota": target.get("summary") or "",
                    "cnDirect": bool(target.get("cnDirect")),
                    "isKeyless": False,
                    "noCard": bool(target.get("noCard", True)),
                    "models": list(target.get("models") or []),
                    "envKeys": [],
                })
                pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
                out_path = pool_store.CUSTOM_PROVIDERS_DIR / f"radar-{slug_base}.json"
                out_path.write_text(json.dumps(plugin_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                reloaded = pool_store.reload_custom_provider_presets()
                activated_res = {"ok": True, "providerId": slug_base, "filePath": str(out_path), "reloaded": reloaded}
            else:
                return {"ok": False, "error": "该线索暂未包含可激活的 providerId 或 OpenAI /v1 接口地址，请先点直达链接查看"}
            if activated_res and activated_res.get("ok"):
                target["read"] = True
                target["status"] = "activated"
                changed = 1
        else:
            return {"ok": False, "error": f"不支持的操作：{act}"}

        if changed:
            _save_events_doc(doc)

    if changed:
        _broadcast_sse("status_update", {"summary": get_sniffer_summary()})

    return {
        "ok": True if (activated_res is None or activated_res.get("ok")) else False,
        "action": act,
        "changed": changed,
        "activated": activated_res,
        "status": get_sniffer_status(),
    }

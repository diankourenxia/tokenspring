#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Continuous Free Model & Provider Discovery Engine
========================================================================
Continuously harvests newly released free AI models and OpenAI-compatible free
providers from live upstream probe catalogs:
  1. mvalentsev/awesome-free-ai-coding (`configs/opencode.json` — 90+ live-probed
     free providers with exact baseUrls, keyless flags, and verified free models)
  2. OpenRouter Live Catalog (`openrouter.ai/api/v1/models` — all live $0/:free models)
  3. ClawLabsAI Ranked Free Models (`ClawLabsAI/free-ai-models/main/data/models.json`)
  4. open-free-llm-api Live Probes (`open-free-llm-api/awesome-freellm-apis/main/status.json`)
  5. Optional local 9-source Radar overview (`radar_bridge.get_radar_overview()`)

Core automated loops (100% zero-spend safe):
  - Connected-account model discovery: detects newly released verified-free models
    on already-connected providers, lightly probes them (HTTP 200 sanity check),
    and auto-merges verified live models into each account's rotation pool.
  - Autonomous keyless provider enrollment: probes newly discovered keyless
    OpenAI-compatible providers and auto-creates `providers/custom.d/radar-*.json`
    + in-pool keyless accounts when healthy and clean.
  - Ranked opportunity watchlist: scores unclaimed CN-direct and Global no-card
    free providers with one-click preset activation (`activate_discovered_provider`).
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import alerts
import balance_checker
import cdp_claim_engine
import gateway_engine
import model_quality
import pool_store
import radar_bridge

USER_AGENT = "TokenSpring-Discovery/1.0"

_DISCOVERY_LOCK = threading.Lock()
_LAST_AUTO_TRY_TS = 0.0

MVALENTSEV_OPENCODE_URL = "https://raw.githubusercontent.com/mvalentsev/awesome-free-ai-coding/main/configs/opencode.json"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
CLAWLABS_MODELS_URL = "https://raw.githubusercontent.com/ClawLabsAI/free-ai-models/main/data/models.json"
FREELM_STATUS_URL = "https://raw.githubusercontent.com/open-free-llm-api/awesome-freellm-apis/main/status.json"

# Map upstream catalog slugs to TokenSpring canonical providerIds
CANONICAL_PROVIDER_MAP: dict[str, str] = {
    "google-ai-studio": "gemini",
    "google-gemini": "gemini",
    "gemini": "gemini",
    "openrouter-free": "openrouter",
    "openrouter": "openrouter",
    "groq-free": "groq",
    "groq": "groq",
    "nvidia-nim": "nvidia-nim",
    "nvidia": "nvidia-nim",
    "ovh-ai-endpoints": "ovhcloud-ai-endpoints",
    "ovhcloud-ai-endpoints": "ovhcloud-ai-endpoints",
    "kilo-code": "kilo-code",
    "siliconflow-cn": "siliconflow",
    "siliconflow": "siliconflow",
    "modelscope": "modelscope",
    "zai-glm": "zhipu",
    "z-ai-zhipu-ai": "zhipu",
    "zhipu": "zhipu",
    "tencent-tokenhub": "tencent-tokenhub",
    "volcengine-ark": "volcengine-ark",
    "cloudflare-workers-ai": "cloudflare-workers-ai",
    "opencode-zen": "opencode-zen",
    "opencode": "opencode-zen",
    "amd": "amd-token-factory",
    "amd-token-factory": "amd-token-factory",
    "cl-d": "clod",
    "clod": "clod",
    "blockrun": "blockrun",
    "pollinations": "pollinations",
    "cohere": "cohere",
    "mistral": "mistral",
    "cerebras": "cerebras",
    "huggingface": "huggingface",
    "deepseek": "deepseek",
    "moonshot": "moonshot",
    "inferaft": "inferaft",
    "longcat": "longcat",
    "crowllm": "crowllm",
    "inferall": "inferall",
    "bazaarlink": "bazaarlink",
    "orcarouter": "orcarouter",
    "meganova": "meganova",
    "opper": "opper",
    "supertoken": "supertoken",
    "tokenrouter": "tokenrouter",
}

# Providers we NEVER surface as free-tier opportunities (paid-only or retired)
EXCLUDED_OPPORTUNITY_IDS: frozenset[str] = frozenset({
    "deepseek",
    "moonshot",
    "huggingface",
    "mistral",
    "mistral-ai",
    "mistral-la-plateforme",
    "runcrate",
    "aihubmix",
    "openai",
    "xai",
    "stability",
    "deapi",
    "github-models",
    "custom",
    "cerebras",
    "sambanova",
    "infron",
    "llm7-io",
    "aion-labs",
    "axforge",
    "ollama-cloud",
    "heli",
    "glhf-chat",
    "vlm-run-gateway",  # keyless lane only exposes a 0.8B toy model
})

# Providers where live /models endpoints are safe to scan for FREE-tagged models directly
SAFE_LIVE_MODEL_SCAN_PROVIDERS: frozenset[str] = frozenset({
    "openrouter",
    "kilo-code",
    "ovhcloud-ai-endpoints",
    "blockrun",
    "groq",
    "nvidia-nim",
})

# Providers where verified-free lists from mvalentsev/opencode.json may safely be synced & probed
SAFE_CATALOG_MODEL_SYNC_PROVIDERS: frozenset[str] = frozenset({
    "openrouter",
    "kilo-code",
    "ovhcloud-ai-endpoints",
    "blockrun",
    "groq",
    "nvidia-nim",
    "gemini",
    "siliconflow",
    "zhipu",
    "modelscope",
    "opencode-zen",
})

_NON_CHAT_RE = re.compile(
    r"(whisper|embed|rerank|bge-|tts|asr|speech|audio|lyria|stable-diffusion|flux|seedream|seedance|"
    r"cogvideo|video|image|moderation|guard|prompt-guard|orpheus|allam|summarise|translate|ocr|3d|realtime)",
    re.IGNORECASE,
)
_TINY_TOY_MODEL_RE = re.compile(r"(?:^|[-_:/])(?:0\.5b|0\.6b|0\.8b|1b|1\.5b|1\.7b|2b)(?:$|[-_:/])", re.IGNORECASE)
_HOT_MODEL_RE = re.compile(
    r"(deepseek-v4|qwen4|qwen3\.8|qwen3\.6|qwen3\.5-397b|glm-5|glm-4\.7|gemma-4|nemotron-3|kimi-k3|minimax-m[34]|gpt-oss-120b|mimo-v2\.6|gemini-3|intellect-4|solar-mini-4|beam-1)",
    re.IGNORECASE,
)
_CN_HINT_RE = re.compile(
    r"(\.cn\b|xf-yun\.com|qnaigc\.com|moark\.com|yingsuan\.top|sensenova|modelscope|siliconflow|dashscope|volces|tencentmaas|bigmodel|china|国内|中国|商汤|讯飞|七牛|魔搭|硅基|智谱|火山|腾讯|阿里|amd\.com\.cn)",
    re.IGNORECASE,
)
_SPAM_OUTPUT_RE = re.compile(r"(<html|<!doctype|cloudflare|access denied|upgrade to pro|buy credits|sponsor)", re.IGNORECASE)


def _report_path() -> Path:
    return pool_store.DATA_DIR / "discovery-report.json"


def _state_path() -> Path:
    return pool_store.DATA_DIR / "discovery-state.json"


def _history_path() -> Path:
    return pool_store.DATA_DIR / "discovery-history.jsonl"


def _digests_dir() -> Path:
    return pool_store.DATA_DIR / "discovery-digests"


def _canonical_pid(raw_id: str, name: str = "") -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", str(raw_id or "").strip().lower()).strip("-")
    if slug in CANONICAL_PROVIDER_MAP:
        return CANONICAL_PROVIDER_MAP[slug]
    slug_n = re.sub(r"[^a-z0-9-]+", "-", str(name or "").strip().lower()).strip("-")
    if slug_n in CANONICAL_PROVIDER_MAP:
        return CANONICAL_PROVIDER_MAP[slug_n]
    return slug or slug_n


def _http_get_json(url: str, timeout: int = 14) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
        },
    )
    opener = gateway_engine._opener_for_url(url)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _load_state() -> dict[str, Any]:
    st = pool_store._read_json(_state_path(), {})
    if not isinstance(st, dict):
        st = {}
    st.setdefault("schemaVersion", 1)
    st.setdefault("firstSeenProviders", {})
    st.setdefault("seenModelsByProvider", {})
    st.setdefault("failedKeylessUntil", {})
    st.setdefault("lastRunAt", "")
    return st


def _save_state(st: dict[str, Any]) -> None:
    st["updatedAt"] = pool_store.iso_now()
    pool_store._atomic_write(_state_path(), st)


def _append_history(entry: dict[str, Any]) -> None:
    try:
        hp = _history_path()
        hp.parent.mkdir(parents=True, exist_ok=True)
        with hp.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# Upstream Live Catalog Fetchers
# ─────────────────────────────────────────────────────────────────────────────

def fetch_mvalentsev_opencode_catalog(timeout: int = 15) -> dict[str, Any]:
    raw = _http_get_json(MVALENTSEV_OPENCODE_URL, timeout=timeout)
    provs_raw = raw.get("provider") if isinstance(raw, dict) else {}
    providers: dict[str, dict[str, Any]] = {}
    if isinstance(provs_raw, dict):
        for raw_pid, cfg in provs_raw.items():
            if not isinstance(cfg, dict):
                continue
            opts = cfg.get("options") if isinstance(cfg.get("options"), dict) else {}
            base_url = str(opts.get("baseURL") or "").strip().rstrip("/")
            if not base_url.startswith(("http://", "https://")):
                continue
            name = str(cfg.get("name") or raw_pid).strip()
            pid = _canonical_pid(raw_pid, name)
            api_key_spec = str(opts.get("apiKey") or "").strip()
            is_keyless = not api_key_spec or api_key_spec.lower() in ("none", "no-key", "keyless")
            env_key = ""
            m_env = re.match(r"^\{env:([A-Z0-9_]+)\}$", api_key_spec)
            if m_env:
                env_key = m_env.group(1)
            models = [
                str(mid).strip()
                for mid in (cfg.get("models") or {}).keys()
                if str(mid).strip() and not str(mid).strip().startswith("~") and not _NON_CHAT_RE.search(str(mid))
            ]
            is_cn = bool(_CN_HINT_RE.search(f"{pid} {name} {base_url}")) and "intl" not in base_url.lower()
            rec = providers.get(pid)
            if rec is None:
                providers[pid] = {
                    "providerId": pid,
                    "sourceSlug": raw_pid,
                    "name": name,
                    "baseUrl": base_url,
                    "isKeyless": is_keyless,
                    "cnDirect": is_cn,
                    "envKeys": [env_key] if env_key else [],
                    "models": models,
                    "sources": ["mvalentsev"],
                }
            else:
                for m in models:
                    if m not in rec["models"]:
                        rec["models"].append(m)
                if is_keyless:
                    rec["isKeyless"] = True
                if env_key and env_key not in rec["envKeys"]:
                    rec["envKeys"].append(env_key)
    return {"ok": True, "count": len(providers), "providers": providers, "updatedAt": pool_store.iso_now()}


def fetch_openrouter_live_free_models(timeout: int = 15) -> dict[str, Any]:
    raw = _http_get_json(OPENROUTER_MODELS_URL, timeout=timeout)
    models: list[dict[str, Any]] = []
    now_ts = time.time()
    for m in (raw.get("data") if isinstance(raw, dict) else []) or []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid or mid.startswith("~") or _NON_CHAT_RE.search(mid):
            continue
        pricing = m.get("pricing") or {}
        is_zero = False
        if mid.endswith(":free") or mid == "openrouter/free":
            is_zero = True
        else:
            try:
                is_zero = float(pricing.get("prompt")) == 0.0 and float(pricing.get("completion")) == 0.0
            except Exception:
                is_zero = False
        if not is_zero:
            continue
        created = float(m.get("created") or 0)
        age_days = round((now_ts - created) / 86400.0, 1) if created > 1_000_000_000 else None
        supported = set(str(x).lower() for x in (m.get("supported_parameters") or []))
        models.append({
            "id": mid,
            "name": str(m.get("name") or mid),
            "contextLength": int(m.get("context_length") or 0),
            "supportsTools": "tools" in supported,
            "ageDays": age_days,
            "isNew7d": bool(age_days is not None and age_days <= 7.5),
        })
    models.sort(key=lambda x: (0 if x["isNew7d"] else 1, -(x["contextLength"] or 0), x["id"]))
    return {"ok": True, "count": len(models), "models": models, "updatedAt": pool_store.iso_now()}


def fetch_clawlabs_ranked_models(timeout: int = 14) -> dict[str, Any]:
    raw = _http_get_json(CLAWLABS_MODELS_URL, timeout=timeout)
    out: list[dict[str, Any]] = []
    for m in (raw.get("models") if isinstance(raw, dict) else []) or []:
        if not isinstance(m, dict) or m.get("excluded"):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid or mid.startswith("~"):
            continue
        out.append({
            "id": mid,
            "name": str(m.get("name") or mid),
            "provider": str(m.get("provider") or ""),
            "rank": m.get("rank"),
            "score": m.get("score") if m.get("score") is not None else m.get("quality"),
            "health": str(m.get("health") or "live"),
            "contextLength": int(m.get("context_window") or 0),
            "supportsTools": bool(m.get("supports_tools")),
        })
    return {"ok": True, "count": len(out), "models": out, "updatedAt": str(raw.get("updated_at") or "")}


def fetch_freellm_status(timeout: int = 14) -> dict[str, Any]:
    raw = _http_get_json(FREELM_STATUS_URL, timeout=timeout)
    by_pid: dict[str, dict[str, Any]] = {}
    for p in (raw.get("providers") if isinstance(raw, dict) else []) or []:
        if not isinstance(p, dict):
            continue
        pid = _canonical_pid(str(p.get("slug") or ""), str(p.get("provider") or ""))
        if not pid:
            continue
        by_pid[pid] = {
            "providerId": pid,
            "name": str(p.get("provider") or pid),
            "status": str(p.get("status") or ""),
            "baseUrl": str(p.get("base_url") or "").strip().rstrip("/"),
            "portalUrl": str(p.get("api_key_url") or "").strip(),
            "quota": str(p.get("tagline") or "").strip(),
            "freeModelsCount": int(p.get("free_models_count") or 0),
            "maxContext": int(p.get("max_context") or 0),
        }
    return {"ok": True, "count": len(by_pid), "providers": by_pid, "updatedAt": str(raw.get("generated_at") or "")}


def _fetch_all_catalogs() -> dict[str, Any]:
    tasks = {
        "mvalentsev_catalog": fetch_mvalentsev_opencode_catalog,
        "openrouter_free": fetch_openrouter_live_free_models,
        "clawlabs_ranked": fetch_clawlabs_ranked_models,
        "freellm_status": fetch_freellm_status,
    }
    res: dict[str, Any] = {}
    source_stats: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        fmap = {ex.submit(fn): sid for sid, fn in tasks.items()}
        for fut in concurrent.futures.as_completed(fmap):
            sid = fmap[fut]
            try:
                data = fut.result()
                res[sid] = data
                source_stats.append({"id": sid, "ok": True, "count": int(data.get("count") or 0), "error": ""})
            except Exception as exc:
                res[sid] = {}
                source_stats.append({"id": sid, "ok": False, "count": 0, "error": str(exc)[:160]})
    try:
        ov = radar_bridge.get_radar_overview()
        res["radar_overview"] = ov if isinstance(ov, dict) else {}
        source_stats.append({
            "id": "radar_overview",
            "ok": bool(ov.get("ok")),
            "count": len(ov.get("providers") or []),
            "error": "",
        })
    except Exception as exc:
        res["radar_overview"] = {}
        source_stats.append({"id": "radar_overview", "ok": False, "count": 0, "error": str(exc)[:160]})
    res["sourceStats"] = source_stats
    return res


def _merge_provider_universe(catalogs: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Merge mvalentsev/opencode.json + freellm_status + radar_overview + OpenRouter into one unified catalog."""
    universe: dict[str, dict[str, Any]] = {}

    def _ensure(pid: str, name: str = "") -> dict[str, Any]:
        if pid not in universe:
            universe[pid] = {
                "providerId": pid,
                "name": name or pid,
                "baseUrl": "",
                "portalUrl": "",
                "quota": "",
                "status": "Active",
                "isKeyless": False,
                "cnDirect": False,
                "noCard": True,
                "requiresCard": False,
                "envKeys": [],
                "models": [],
                "freeModelsCount": 0,
                "maxContext": 0,
                "sources": [],
            }
        return universe[pid]

    # 1. mvalentsev verified OpenAI-compatible catalog (highest structural accuracy)
    for pid, p in (catalogs.get("mvalentsev_catalog", {}).get("providers") or {}).items():
        rec = _ensure(pid, p["name"])
        rec["name"] = p["name"] or rec["name"]
        if p.get("baseUrl"):
            rec["baseUrl"] = p["baseUrl"]
        rec["isKeyless"] = bool(rec["isKeyless"] or p.get("isKeyless"))
        rec["cnDirect"] = bool(rec["cnDirect"] or p.get("cnDirect"))
        for ek in p.get("envKeys") or []:
            if ek and ek not in rec["envKeys"]:
                rec["envKeys"].append(ek)
        for m in p.get("models") or []:
            if m and m not in rec["models"]:
                rec["models"].append(m)
        rec["freeModelsCount"] = max(rec["freeModelsCount"], len(rec["models"]))
        if "mvalentsev" not in rec["sources"]:
            rec["sources"].append("mvalentsev")

    # 2. freellm_status live operational probes & portalUrls
    for pid, p in (catalogs.get("freellm_status", {}).get("providers") or {}).items():
        rec = _ensure(pid, p["name"])
        if not rec["baseUrl"] and p.get("baseUrl"):
            rec["baseUrl"] = p["baseUrl"]
        if not rec["portalUrl"] and p.get("portalUrl"):
            rec["portalUrl"] = p["portalUrl"]
        if not rec["quota"] and p.get("quota"):
            rec["quota"] = p["quota"]
        if p.get("status"):
            rec["status"] = p["status"]
        rec["freeModelsCount"] = max(rec["freeModelsCount"], int(p.get("freeModelsCount") or 0))
        rec["maxContext"] = max(rec["maxContext"], int(p.get("maxContext") or 0))
        if "freellm_status" not in rec["sources"]:
            rec["sources"].append("freellm_status")

    # 3. Local radar overview (rich Chinese quota descriptions + portal links + noCard flags)
    for p in (catalogs.get("radar_overview", {}).get("providers") or []):
        if not isinstance(p, dict):
            continue
        pid = _canonical_pid(str(p.get("id") or ""), str(p.get("name") or ""))
        if not pid:
            continue
        rec = _ensure(pid, str(p.get("name") or pid))
        if p.get("portalUrl") and not rec["portalUrl"]:
            rec["portalUrl"] = str(p["portalUrl"]).strip()
        if p.get("baseUrl") and not rec["baseUrl"]:
            rec["baseUrl"] = str(p["baseUrl"]).strip().rstrip("/")
        if p.get("quota"):
            rec["quota"] = str(p["quota"]).strip()
        elif p.get("summary") and not rec["quota"]:
            rec["quota"] = str(p["summary"]).strip()
        if p.get("cnDirect") or str(p.get("region") or "") == "国内":
            rec["cnDirect"] = True
        if p.get("requiresCard") and not p.get("noCard"):
            rec["requiresCard"] = True
            rec["noCard"] = False
        for m in p.get("sampleModels") or []:
            ms = str(m).strip()
            if ms and not ms.startswith("+") and not _NON_CHAT_RE.search(ms) and ms not in rec["models"]:
                rec["models"].append(ms)
        rec["freeModelsCount"] = max(rec["freeModelsCount"], int(p.get("freeModelsCount") or 0), len(rec["models"]))
        if "radar" not in rec["sources"]:
            rec["sources"].append("radar")

    # 4. OpenRouter live free models
    or_models = catalogs.get("openrouter_free", {}).get("models") or []
    if or_models:
        rec = _ensure("openrouter", "OpenRouter")
        rec["baseUrl"] = rec["baseUrl"] or "https://openrouter.ai/api/v1"
        rec["portalUrl"] = rec["portalUrl"] or "https://openrouter.ai/settings/keys"
        for m in or_models:
            mid = m["id"]
            if mid not in rec["models"]:
                rec["models"].append(mid)
        rec["freeModelsCount"] = max(rec["freeModelsCount"], len(or_models))
        if "openrouter_live" not in rec["sources"]:
            rec["sources"].append("openrouter_live")

    # 5. Built-in / custom preset metadata enrichment (portalUrl / quotaNote)
    for pid, preset in pool_store.PRESET_BY_ID.items():
        if pid in universe:
            if not universe[pid]["portalUrl"] and preset.get("portalUrl"):
                universe[pid]["portalUrl"] = str(preset["portalUrl"])
            if not universe[pid]["quota"] and preset.get("quotaNote"):
                universe[pid]["quota"] = str(preset["quotaNote"])
            if preset.get("cnDirect"):
                universe[pid]["cnDirect"] = True

    return universe


# ─────────────────────────────────────────────────────────────────────────────
# Safe Live Probing Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _probe_single_model(acc_like: dict[str, Any], model_id: str, timeout: int = 14) -> tuple[bool, int, int, str]:
    """Run a lightweight 3-in-1 quality probe (instruction-following + arithmetic 9+8=17 + valid JSON)."""
    ok, status, resp, err, latency = gateway_engine._call_upstream_chat(
        acc_like,
        model_id,
        [{"role": "user", "content": model_quality.QUALITY_PROBE_PROMPT}],
        max_tokens=96,
        temperature=0.0,
        timeout=timeout,
    )
    if not ok:
        return False, int(status or 0), int(latency or 0), str(err or "")[:140]
    txt, _, _, _ = gateway_engine._extract_reply_and_tokens(resp)
    passed, q_score, reason = model_quality.evaluate_quality_probe_reply(txt)
    if not passed:
        return False, int(status or 200), int(latency or 0), f"quality_reject({q_score}): {reason}"
    return True, int(status or 200), int(latency or 0), f"Q={q_score} · {reason}"


def _scan_live_free_models_for_account(acc: dict[str, Any]) -> list[str]:
    """Query live /models ONLY on strictly safe free-tagged or all-free providers."""
    pid = str(acc.get("providerId") or "")
    if pid not in SAFE_LIVE_MODEL_SCAN_PROVIDERS:
        return []
    base = str(acc.get("baseUrl") or "").rstrip("/")
    if not base:
        return []
    st, d, _, _ = balance_checker._http_get_json(f"{base}/models", acc.get("apiKey") or "no-key", timeout=10)
    if st != 200:
        return []
    raw_list = d.get("data") if isinstance(d, dict) else (d.get("raw") if isinstance(d, dict) else [])
    if not isinstance(raw_list, list):
        return []

    out: list[str] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid.startswith("~") or _NON_CHAT_RE.search(mid) or _TINY_TOY_MODEL_RE.search(mid):
            continue
        if pid == "openrouter":
            pricing = item.get("pricing") or {}
            is_free = mid.endswith(":free") or mid == "openrouter/free"
            if not is_free:
                try:
                    is_free = float(pricing.get("prompt")) == 0.0 and float(pricing.get("completion")) == 0.0
                except Exception:
                    is_free = False
            if not is_free:
                continue
        elif pid == "kilo-code":
            low = mid.lower()
            if not (low.endswith(":free") or low.endswith("-free") or "/free" in low):
                continue
        elif pid == "blockrun":
            pricing = item.get("pricing") or {}
            try:
                if not (pricing and float(pricing.get("input")) == 0.0 and float(pricing.get("output")) == 0.0):
                    continue
            except Exception:
                continue
        elif pid == "nvidia-nim":
            if not _HOT_MODEL_RE.search(mid):
                continue
        out.append(mid)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 1. Sync & Discover New Free Models on Already-Connected Accounts
# ─────────────────────────────────────────────────────────────────────────────

def sync_connected_account_models(
    universe: dict[str, dict[str, Any]],
    *,
    probe_new: bool = True,
    max_probes: int = 10,
    claw_health_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Discover & verify newly released HIGH-QUALITY free models on connected accounts (blocks weak/sick/paid)."""
    settings = pool_store.load_settings()
    min_q = str(settings.get("minModelQualityTier") or "A").strip().upper()
    blocked_pats = settings.get("blockedModelPatterns") or []
    health_map = claw_health_map or {}
    pool = pool_store.load_pool_raw()
    accs = [
        a for a in (pool.get("accounts") or [])
        if a.get("enabled") and a.get("apiKey") and not gateway_engine._is_paid_only_provider(a.get("providerId") or "")
    ]
    discoveries: list[dict[str, Any]] = []
    probes_used = 0

    for acc in accs:
        pid = str(acc.get("providerId") or "")
        if pid not in SAFE_CATALOG_MODEL_SYNC_PROVIDERS:
            continue
        existing = set(str(m).strip() for m in (acc.get("models") or []) if str(m).strip())
        if acc.get("defaultModel"):
            existing.add(str(acc["defaultModel"]).strip())

        cand_list: list[str] = []
        # Verified-free catalog models from mvalentsev + OpenRouter (strictly quality-gated!)
        u_rec = universe.get(pid) or {}
        for m in u_rec.get("models") or []:
            ms = str(m).strip()
            if not ms or ms in existing or ms in cand_list:
                continue
            if pid == "openrouter" and not (ms.endswith(":free") or ms == "openrouter/free"):
                continue
            if pid == "kilo-code" and not (ms.lower().endswith(":free") or ms.lower().endswith("-free") or "/free" in ms.lower()):
                continue
            if not model_quality.is_model_allowed(
                ms,
                min_tier=min_q,
                provider_id=pid,
                blocked_patterns=blocked_pats,
                claw_health=health_map.get(ms, ""),
            ):
                continue
            cand_list.append(ms)

        # Live /models scan on strictly free-tagged / all-free providers (strictly quality-gated!)
        if pid in SAFE_LIVE_MODEL_SCAN_PROVIDERS:
            for m in _scan_live_free_models_for_account(acc):
                if m in existing or m in cand_list:
                    continue
                if not model_quality.is_model_allowed(
                    m,
                    min_tier=min_q,
                    provider_id=pid,
                    blocked_patterns=blocked_pats,
                    claw_health=health_map.get(m, ""),
                ):
                    continue
                cand_list.append(m)

        if not cand_list:
            continue

        # Prioritize newest high-capability models first
        cand_list.sort(key=lambda m: (0 if _HOT_MODEL_RE.search(m) else 1, len(m), m))

        verified_new: list[dict[str, Any]] = []
        for mid in cand_list[:4]:
            if not probe_new:
                verified_new.append({"model": mid, "verified": False, "latencyMs": 0})
                continue
            if probes_used >= max_probes:
                break
            probes_used += 1
            ok, st, lat, detail = _probe_single_model(acc, mid, timeout=12)
            if ok:
                verified_new.append({"model": mid, "verified": True, "latencyMs": lat, "preview": detail[:60]})

        if verified_new:
            new_mids = [x["model"] for x in verified_new]
            with pool_store._LOCK:
                fresh_pool = pool_store.load_pool_raw()
                for a in fresh_pool["accounts"]:
                    if a["id"] != acc["id"]:
                        continue
                    merged = list(a.get("models") or [])
                    for nm in new_mids:
                        if nm not in merged:
                            merged.append(nm)
                    a["models"] = merged[:24]
                    # If the account was previously down and a newly verified model works, revive it!
                    if a.get("lastStatus") == "error" and any(x.get("verified") for x in verified_new):
                        best = next(x["model"] for x in verified_new if x.get("verified"))
                        a["defaultModel"] = best
                        a["inPool"] = True
                        a["lastStatus"] = "healthy"
                        a["lastError"] = ""
                        a["lastErrorCode"] = 0
                        a["nextPatrolAt"] = 0.0
                    break
                pool_store.save_pool_raw(fresh_pool)

            discoveries.append({
                "accountId": acc["id"],
                "providerId": pid,
                "providerName": acc.get("providerName") or pid,
                "addedModels": new_mids,
                "verifiedDetails": verified_new,
            })

    return discoveries


# ─────────────────────────────────────────────────────────────────────────────
# 2. Autonomous Keyless Provider Discovery & Enrollment
# ─────────────────────────────────────────────────────────────────────────────

def _build_plugin_dict(rec: dict[str, Any]) -> dict[str, Any]:
    pid = rec["providerId"]
    is_cn = bool(rec.get("cnDirect"))
    is_keyless = bool(rec.get("isKeyless"))
    models = [str(m).strip() for m in (rec.get("models") or []) if str(m).strip() and not _NON_CHAT_RE.search(str(m))][:14]
    env_keys = list(rec.get("envKeys") or [])
    if not env_keys:
        env_keys = [re.sub(r"[^A-Z0-9]+", "_", pid.upper()).strip("_") + "_API_KEY"]
    caps = ["chat", "coding"]
    if any(_HOT_MODEL_RE.search(m) for m in models):
        caps.append("tools")
    return {
        "providerId": pid,
        "name": str(rec.get("name") or pid),
        "region": "cn" if is_cn else "global",
        "regionLabel": "国内直连" if is_cn else ("海外免Key" if is_keyless else "海外免费"),
        "cnDirect": is_cn,
        "noCard": bool(rec.get("noCard", True)),
        "freeTier": True,
        "tierBadge": "免Key免费" if is_keyless else ("国内免费" if is_cn else "免费层"),
        "planStyle": "pro",
        "baseUrl": str(rec.get("baseUrl") or "").strip().rstrip("/"),
        "portalUrl": str(rec.get("portalUrl") or "").strip(),
        "defaultModel": models[0] if models else "auto",
        "freeModels": models,
        "dailyLimit": 200 if is_keyless else 500,
        "rpmLimit": 2 if is_keyless else 15,
        "quotaNote": str(rec.get("quota") or ("全网自动发掘 · 免Key免费通道" if is_keyless else "全网自动发掘 · OpenAI 兼容免费通道"))[:180],
        "localEnvKeys": env_keys,
        "extraHeaders": {},
        "capabilities": caps,
    }


def discover_and_enroll_keyless(
    universe: dict[str, dict[str, Any]],
    state: dict[str, Any],
    *,
    auto_enroll: bool = True,
    max_probes: int = 5,
) -> list[dict[str, Any]]:
    """Live-probe newly discovered keyless providers and optionally auto-enroll healthy ones."""
    pool_pids = {str(a.get("providerId") or "") for a in (pool_store.load_pool_raw().get("accounts") or [])}
    failed_until = state.get("failedKeylessUntil") if isinstance(state.get("failedKeylessUntil"), dict) else {}
    now_ts = time.time()

    enrolled: list[dict[str, Any]] = []
    probes_used = 0
    for pid, rec in universe.items():
        if pid in pool_pids or pid in EXCLUDED_OPPORTUNITY_IDS or pool_store.is_retired_or_paid_provider(pid):
            continue
        if not rec.get("isKeyless") or not rec.get("baseUrl"):
            continue
        if float(failed_until.get(pid) or 0.0) > now_ts:
            continue
        # Require at least one high-quality non-toy chat model (passes configured quality gate!)
        settings_k = pool_store.load_settings()
        min_qk = str(settings_k.get("minModelQualityTier") or "A").strip().upper()
        blocked_k = settings_k.get("blockedModelPatterns") or []
        cand_models = [
            m for m in (rec.get("models") or [])
            if model_quality.is_model_allowed(m, min_tier=min_qk, provider_id=pid, blocked_patterns=blocked_k)
        ]
        if not cand_models:
            continue
        if probes_used >= max_probes:
            break
        probes_used += 1

        test_acc = {"baseUrl": rec["baseUrl"], "apiKey": "no-key", "extraHeaders": {}}
        working_model = ""
        working_lat = 0
        last_err = ""
        for mid in cand_models[:2]:
            ok, st, lat, detail = _probe_single_model(test_acc, mid, timeout=12)
            if ok:
                working_model = mid
                working_lat = lat
                break
            last_err = f"HTTP {st}: {detail}"

        if not working_model:
            failed_until[pid] = now_ts + 24 * 3600
            continue

        # Move verified model to front
        rec_copy = dict(rec)
        rec_copy["models"] = [working_model] + [m for m in cand_models if m != working_model]
        entry = {
            "providerId": pid,
            "name": rec_copy["name"],
            "baseUrl": rec_copy["baseUrl"],
            "verifiedModel": working_model,
            "latencyMs": working_lat,
            "enrolled": False,
            "filePath": "",
        }
        if auto_enroll:
            plugin_obj = _build_plugin_dict(rec_copy)
            pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^a-z0-9_-]+", "-", pid.lower()).strip("-_")[:48]
            out_path = pool_store.CUSTOM_PROVIDERS_DIR / f"radar-{slug}.json"
            out_path.write_text(json.dumps(plugin_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            pool_store.reload_custom_provider_presets()
            up = pool_store.upsert_account({
                "providerId": pid,
                "alias": f"{rec_copy['name']} · 自动发掘免Key",
                "apiKey": "no-key",
                "keySource": "discovery_keyless",
                "defaultModel": working_model,
                "models": rec_copy["models"][:12],
                "inPool": True,
                "enabled": True,
                "priority": 50,
                "note": f"由持续发掘引擎实测 {working_lat}ms 自动入池",
            })
            entry["enrolled"] = bool(up.get("ok"))
            entry["filePath"] = str(out_path)
            entry["accountId"] = (up.get("account") or {}).get("id") or ""
            alerts.emit_alert(
                f"discovery:keyless_enrolled:{pid}",
                level="info",
                title=f"自动发掘并接入免 Key 免费渠道：{rec_copy['name']}",
                message=f"实测模型 {working_model} 可用（{working_lat}ms），已写入热插拔配置并自动加入免费号池。",
                provider_id=pid,
                account_id=entry["accountId"],
                cooldown_sec=7 * 86400,
            )
        enrolled.append(entry)

    state["failedKeylessUntil"] = {k: v for k, v in failed_until.items() if float(v or 0.0) > now_ts}
    return enrolled


# ─────────────────────────────────────────────────────────────────────────────
# 3. Ranked Unclaimed Opportunity Watchlist & One-Click Activation
# ─────────────────────────────────────────────────────────────────────────────

def _score_opportunity(rec: dict[str, Any], has_preset: bool, has_recipe: bool) -> int:
    score = 50
    if rec.get("isKeyless"):
        score += 24
    if rec.get("cnDirect"):
        score += 18
    if rec.get("noCard") and not rec.get("requiresCard"):
        score += 10
    if rec.get("requiresCard"):
        score -= 14
    if str(rec.get("status") or "").lower() == "operational":
        score += 8
    elif str(rec.get("status") or "").lower() == "offline":
        score -= 30
    mcnt = max(int(rec.get("freeModelsCount") or 0), len(rec.get("models") or []))
    if mcnt >= 15:
        score += 14
    elif mcnt >= 5:
        score += 9
    elif mcnt >= 2:
        score += 5
    if any(_HOT_MODEL_RE.search(m) for m in (rec.get("models") or [])):
        score += 10
    if len(rec.get("sources") or []) >= 2:
        score += 6
    if has_preset:
        score += 4
    if has_recipe:
        score += 4
    return max(10, min(99, score))


def build_opportunities(
    universe: dict[str, dict[str, Any]],
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (all_ranked_opportunities, newly_seen_opportunities_this_run)."""
    pool_pids = {str(a.get("providerId") or "") for a in (pool_store.load_pool_raw().get("accounts") or []) if a.get("enabled")}
    recipe_pids = {str(r.get("providerId") or "") for r in cdp_claim_engine.load_recipes()}
    first_seen = state.get("firstSeenProviders") if isinstance(state.get("firstSeenProviders"), dict) else {}
    now_iso = pool_store.iso_now()

    all_opps: list[dict[str, Any]] = []
    new_opps: list[dict[str, Any]] = []

    for pid, rec in universe.items():
        if pid in pool_pids or pid in EXCLUDED_OPPORTUNITY_IDS or pool_store.is_retired_or_paid_provider(pid):
            continue
        if not rec.get("baseUrl"):
            continue
        # Skip providers with zero known models unless they have an explicit free quota description
        if not rec.get("models") and not rec.get("quota"):
            continue
        has_preset = pid in pool_store.PRESET_BY_ID
        has_recipe = pid in recipe_pids
        is_new = pid not in first_seen
        if is_new:
            first_seen[pid] = now_iso
        score = _score_opportunity(rec, has_preset, has_recipe)
        item = {
            "providerId": pid,
            "name": rec["name"],
            "cnDirect": bool(rec.get("cnDirect")),
            "region": "国内直连" if rec.get("cnDirect") else "海外免费",
            "isKeyless": bool(rec.get("isKeyless")),
            "noCard": bool(rec.get("noCard", True)) and not bool(rec.get("requiresCard")),
            "baseUrl": rec["baseUrl"],
            "portalUrl": rec.get("portalUrl") or "",
            "quota": str(rec.get("quota") or "")[:180],
            "models": (rec.get("models") or [])[:10],
            "modelCount": max(int(rec.get("freeModelsCount") or 0), len(rec.get("models") or [])),
            "hotModels": [m for m in (rec.get("models") or []) if _HOT_MODEL_RE.search(m)][:5],
            "sources": rec.get("sources") or [],
            "hasPreset": has_preset,
            "hasCdpRecipe": has_recipe,
            "score": score,
            "firstSeenAt": first_seen[pid],
            "isNew": is_new,
        }
        all_opps.append(item)
        if is_new:
            new_opps.append(item)

    state["firstSeenProviders"] = first_seen
    all_opps.sort(key=lambda x: (-x["score"], -x["modelCount"], x["name"]))
    new_opps.sort(key=lambda x: (-x["score"], -x["modelCount"], x["name"]))
    return all_opps, new_opps


def activate_discovered_provider(provider_id: str, *, enroll_if_keyless: bool = True) -> dict[str, Any]:
    """Materialize any discovered provider into `providers/custom.d/radar-<slug>.json` and hot-reload presets."""
    target = _canonical_pid(provider_id)
    if not target:
        return {"ok": False, "error": "请提供有效的 providerId"}
    retired_reason = pool_store.get_retired_free_reason(target)
    if retired_reason or target in EXCLUDED_OPPORTUNITY_IDS:
        return {"ok": False, "error": f"该渠道已过滤（无免费 API 额度）：{retired_reason or target}"}

    report = get_discovery_status()
    opp = next((x for x in (report.get("opportunities") or []) if x.get("providerId") == target), None)
    if not opp:
        # Try live fetch once if cache empty
        catalogs = _fetch_all_catalogs()
        universe = _merge_provider_universe(catalogs)
        rec = universe.get(target)
        if not rec or not rec.get("baseUrl"):
            return {"ok": False, "error": f"未在发掘库中找到可激活渠道：{target}"}
    else:
        rec = {
            "providerId": opp["providerId"],
            "name": opp["name"],
            "baseUrl": opp["baseUrl"],
            "portalUrl": opp.get("portalUrl") or "",
            "quota": opp.get("quota") or "",
            "cnDirect": bool(opp.get("cnDirect")),
            "isKeyless": bool(opp.get("isKeyless")),
            "noCard": bool(opp.get("noCard", True)),
            "models": list(opp.get("models") or []),
            "envKeys": [],
        }

    plugin_obj = _build_plugin_dict(rec)
    pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9_-]+", "-", target.lower()).strip("-_")[:48]
    out_path = pool_store.CUSTOM_PROVIDERS_DIR / f"radar-{slug}.json"
    out_path.write_text(json.dumps(plugin_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    reloaded = pool_store.reload_custom_provider_presets()

    enrolled_acc = None
    if enroll_if_keyless and rec.get("isKeyless"):
        up = pool_store.upsert_account({
            "providerId": target,
            "alias": f"{rec['name']} · 免Key免费",
            "apiKey": "no-key",
            "keySource": "discovery_keyless",
            "inPool": True,
            "enabled": True,
            "priority": 50,
        })
        if up.get("ok"):
            enrolled_acc = up.get("account")

    return {
        "ok": True,
        "providerId": target,
        "filePath": str(out_path),
        "plugin": plugin_obj,
        "reloaded": reloaded,
        "enrolledAccountId": (enrolled_acc or {}).get("id") if isinstance(enrolled_acc, dict) else None,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Public Entrypoints: run_discovery_cycle / get_discovery_status / maybe_auto_discover
# ─────────────────────────────────────────────────────────────────────────────

def render_discovery_markdown(report: dict[str, Any]) -> str:
    s = report.get("summary") or {}
    lines = [
        f"# TokenSpring 持续免费模型发掘简报 · {str(report.get('scannedAt') or '')[:10]}",
        "",
        f"> 扫描时间：{report.get('scannedAt', '—')} ｜ 耗时：{report.get('durationMs', 0)}ms ｜ "
        f"全网源：{s.get('okSources', 0)}/{s.get('totalSources', 0)} 在线 ｜ "
        f"总计监测免费渠道：**{s.get('universeProviders', 0)} 家** ｜ OpenRouter 实时 `:free` 模型：**{s.get('openrouterFreeCount', 0)} 个**",
        "",
    ]
    added_models = report.get("connectedModelAdditions") or []
    if added_models:
        lines.append("## 一、已接入通道新发掘并验证通过的免费模型")
        for item in added_models:
            lines.append(f"- **{item['providerName']} (`{item['providerId']}`)**: " + ", ".join(f"`{m}`" for m in item["addedModels"]))
        lines.append("")

    keyless = report.get("keylessAutoEnrolled") or []
    if keyless:
        lines.append("## 二、自动发掘并接入的免 Key 免费渠道")
        for k in keyless:
            lines.append(f"- **{k['name']} (`{k['providerId']}`)** · 模型 `{k['verifiedModel']}` · {k['latencyMs']}ms · 已入池={k['enrolled']}")
        lines.append("")

    cn_opps = [x for x in (report.get("opportunities") or []) if x.get("cnDirect")][:8]
    if cn_opps:
        lines.append("## 三、国内直连免代理待接入机会（Top 8）")
        for x in cn_opps:
            tag = "已建预设" if x["hasPreset"] else "可一键激活"
            mods = ", ".join(x["models"][:4]) or "见控制台"
            lines.append(f"- **{x['name']} (`{x['providerId']}`)** [{tag} · {x['score']}分] — {x['quota'] or mods} | 模型：`{mods}` | {x['portalUrl'] or x['baseUrl']}")
        lines.append("")

    gl_opps = [x for x in (report.get("opportunities") or []) if not x.get("cnDirect") and x.get("noCard")][:12]
    if gl_opps:
        lines.append("## 四、海外免绑卡高额待接入机会（Top 12）")
        for x in gl_opps:
            tag = "免Key" if x["isKeyless"] else ("已建预设" if x["hasPreset"] else "可一键激活")
            mods = ", ".join(x["models"][:4]) or "见官网"
            lines.append(f"- **{x['name']} (`{x['providerId']}`)** [{tag} · {x['score']}分 · {x['modelCount']}模型] — {x['quota'][:90] or mods} | {x['portalUrl'] or x['baseUrl']}")
        lines.append("")

    or_new = report.get("openrouterFreeModels") or []
    if or_new:
        lines.append("## 五、OpenRouter 实时 `:free` 模型池")
        for m in or_new[:15]:
            badge = "🆕7天内上新" if m.get("isNew7d") else f"{int((m.get('contextLength') or 0) / 1000)}K"
            lines.append(f"- `{m['id']}` ({badge}{' · Tools' if m.get('supportsTools') else ''})")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def run_discovery_cycle(
    *,
    sync_connected: bool = True,
    probe_new_models: bool = True,
    auto_enroll_keyless: bool | None = None,
    save_digest: bool = False,
) -> dict[str, Any]:
    """Run one complete free-model & provider discovery cycle across all live catalogs."""
    if not _DISCOVERY_LOCK.acquire(blocking=False):
        cached = get_discovery_status()
        cached["busy"] = True
        cached["message"] = "持续发掘任务正在进行中，先返回最近一次结果"
        return cached

    t0 = time.time()
    try:
        settings = pool_store.load_settings()
        if auto_enroll_keyless is None:
            auto_enroll_keyless = bool(settings.get("discoveryAutoEnrollKeyless", True))

        state = _load_state()
        catalogs = _fetch_all_catalogs()
        universe = _merge_provider_universe(catalogs)

        claw_models = catalogs.get("clawlabs_ranked", {}).get("models") or []
        claw_health_map = {
            str(cm.get("id") or "").strip(): str(cm.get("health") or "").strip()
            for cm in claw_models
            if isinstance(cm, dict) and cm.get("id")
        }

        connected_additions: list[dict[str, Any]] = []
        if sync_connected:
            connected_additions = sync_connected_account_models(
                universe,
                probe_new=probe_new_models,
                max_probes=10,
                claw_health_map=claw_health_map,
            )

        keyless_enrolled = discover_and_enroll_keyless(
            universe,
            state,
            auto_enroll=bool(auto_enroll_keyless),
            max_probes=5,
        )

        opportunities, new_opportunities = build_opportunities(universe, state)

        or_models = catalogs.get("openrouter_free", {}).get("models") or []
        source_stats = catalogs.get("sourceStats") or []
        ok_sources = sum(1 for s in source_stats if s.get("ok"))

        total_added_models = sum(len(x.get("addedModels") or []) for x in connected_additions)
        cn_opps = [x for x in opportunities if x.get("cnDirect")]
        global_nocard_opps = [x for x in opportunities if not x.get("cnDirect") and x.get("noCard")]

        scanned_at = pool_store.iso_now()
        duration_ms = int((time.time() - t0) * 1000)

        report = {
            "ok": ok_sources > 0,
            "scannedAt": scanned_at,
            "durationMs": duration_ms,
            "sourceStats": source_stats,
            "summary": {
                "okSources": ok_sources,
                "totalSources": len(source_stats),
                "universeProviders": len(universe),
                "openrouterFreeCount": len(or_models),
                "clawRankedCount": len(claw_models),
                "connectedModelAdditionsCount": total_added_models,
                "keylessAutoEnrolledCount": len(keyless_enrolled),
                "opportunityCount": len(opportunities),
                "cnOpportunityCount": len(cn_opps),
                "globalNoCardOpportunityCount": len(global_nocard_opps),
                "newOpportunitiesThisRun": len(new_opportunities),
                "headline": (
                    f"监测 {len(universe)} 家免费源 · 本轮新验证入池 {total_added_models} 个模型"
                    + (f" + {len(keyless_enrolled)} 家免Key新通道" if keyless_enrolled else "")
                    + f" · 发现 {len(cn_opps)} 家国内直连 / {len(global_nocard_opps)} 家海外免卡待接入机会"
                ),
            },
            "connectedModelAdditions": connected_additions,
            "keylessAutoEnrolled": keyless_enrolled,
            "newOpportunities": new_opportunities[:20],
            "opportunities": opportunities[:60],
            "openrouterFreeModels": or_models[:30],
            "clawRankedModels": claw_models[:20],
        }

        state["lastRunAt"] = scanned_at
        _save_state(state)
        pool_store._atomic_write(_report_path(), report)

        if total_added_models > 0 or keyless_enrolled or new_opportunities:
            _append_history({
                "ts": scanned_at,
                "addedModels": connected_additions,
                "keylessEnrolled": keyless_enrolled,
                "newOpportunityIds": [x["providerId"] for x in new_opportunities[:15]],
                "universeProviders": len(universe),
            })

        if total_added_models > 0:
            preview = "; ".join(
                f"{x['providerId']}: {', '.join(x['addedModels'][:3])}"
                for x in connected_additions[:3]
            )
            alerts.emit_alert(
                f"discovery:models:{scanned_at[:10]}:{total_added_models}",
                level="info",
                title=f"新发掘并验证 {total_added_models} 个免费模型",
                message=f"已自动加入对应通道轮转池：{preview}",
                cooldown_sec=12 * 3600,
            )

        if save_digest or total_added_models > 0 or keyless_enrolled:
            ddir = _digests_dir()
            ddir.mkdir(parents=True, exist_ok=True)
            digest_path = ddir / f"{pool_store.today_key()}.md"
            digest_path.write_text(render_discovery_markdown(report), encoding="utf-8")
            report["digestPath"] = str(digest_path)

        return report
    finally:
        _DISCOVERY_LOCK.release()


def get_discovery_status() -> dict[str, Any]:
    rep = pool_store._read_json(_report_path(), None)
    if not isinstance(rep, dict):
        return {
            "ok": True,
            "empty": True,
            "scannedAt": "",
            "summary": {
                "okSources": 0,
                "totalSources": 5,
                "universeProviders": 0,
                "openrouterFreeCount": 0,
                "connectedModelAdditionsCount": 0,
                "keylessAutoEnrolledCount": 0,
                "opportunityCount": 0,
                "cnOpportunityCount": 0,
                "globalNoCardOpportunityCount": 0,
                "newOpportunitiesThisRun": 0,
                "headline": "尚未运行持续免费模型发掘，点击「立即发掘新模型」开始全网探测。",
            },
            "connectedModelAdditions": [],
            "keylessAutoEnrolled": [],
            "newOpportunities": [],
            "opportunities": [],
            "openrouterFreeModels": [],
            "clawRankedModels": [],
        }
    # Overlay live hasPreset & connected status so UI stays fresh after activations
    pool_pids = {str(a.get("providerId") or "") for a in (pool_store.load_pool_raw().get("accounts") or []) if a.get("enabled")}
    recipe_pids = {str(r.get("providerId") or "") for r in cdp_claim_engine.load_recipes()}
    filtered_opps = []
    for o in rep.get("opportunities") or []:
        if not isinstance(o, dict) or o.get("providerId") in pool_pids:
            continue
        o["hasPreset"] = o.get("providerId") in pool_store.PRESET_BY_ID
        o["hasCdpRecipe"] = o.get("providerId") in recipe_pids
        filtered_opps.append(o)
    rep["opportunities"] = filtered_opps
    return rep


def maybe_auto_discover() -> dict[str, Any]:
    """Background patrol hook: run discovery automatically every `discoveryAutoScanHours` (default 6h)."""
    global _LAST_AUTO_TRY_TS
    now_ts = time.time()
    if (now_ts - _LAST_AUTO_TRY_TS) < 1800:
        return {"ok": True, "skipped": True, "reason": "cooldown"}

    settings = pool_store.load_settings()
    max_age_sec = max(3600, int(settings.get("discoveryAutoScanHours") or 6) * 3600)
    cur = get_discovery_status()
    scanned_at = str(cur.get("scannedAt") or "").strip()
    last_ts = 0.0
    if scanned_at:
        try:
            last_ts = dt.datetime.fromisoformat(scanned_at).timestamp()
        except Exception:
            last_ts = 0.0
    if last_ts > 0 and (now_ts - last_ts) < max_age_sec:
        return {"ok": True, "skipped": True, "reason": "fresh", "scannedAt": scanned_at}

    _LAST_AUTO_TRY_TS = now_ts
    try:
        rep = run_discovery_cycle(
            sync_connected=True,
            probe_new_models=True,
            auto_enroll_keyless=bool(settings.get("discoveryAutoEnrollKeyless", True)),
            save_digest=False,
        )
        return {
            "ok": bool(rep.get("ok")),
            "skipped": False,
            "scannedAt": rep.get("scannedAt"),
            "summary": rep.get("summary"),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}

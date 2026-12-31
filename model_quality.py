#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Model Quality Classifier, Filter & Probe Gate
====================================================================
Single source of truth for rating free LLM models into transparent quality tiers
so weak/toy/translation-only/sick models never pollute `auto:*` routes or enter
the pool via continuous discovery.

Tiers (ordered high -> low):
  S     (90–99): True frontier / flagship non-Flash models & >=100B+ behemoths
                 (DeepSeek V4 Pro / R1 full, GLM 5.4 / 5.3 full, Kimi K3 Pro,
                 MiniMax M3/M4 full, Step-5, Gemini 4 / Pro, Qwen 3.5 397B/122B /
                 Qwen 3 235B / Coder 480B, Nemotron 3 Ultra 550B / Super 120B,
                 GPT-OSS 120B, Beam 501B, Intellect-4).
                 NOTE: Flash / FlashX / Economy / Turbo / Lite / Mini / Nano / <=35B
                 variants are explicitly excluded from S.
  A     (76–87): Strong daily workhorses — next-gen Flash/Turbo models (DeepSeek V4.1
                 Flash, GLM 5.3 Flash, MiniMax M3.1 Flash, Gemini 3.5/3.6/3.8 Flash,
                 Qwen 3.8 Flash, Hy4 Flash, MiMo V2.6 Flash, Doubao Seed 2.2 Turbo,
                 LongCat 2.5/2.6) and strong 24B–70B models (Qwen 4 35B-A3B,
                 Qwen 3.8 27B, Gemma 4 31B/26B, Llama 3.3 70B / 4 Scout, Command-A,
                 Nemotron 30B Lightning/Omni, Mistral Small 3, DeepSeek V3).
  B     (58–72): Lightweight 7B–20B models (GLM-4-9B, Qwen3-8B, Qwen2.5-7B,
                 Llama 3.1 8B, GPT-OSS 20B), older-gen Flash/Lite (GLM-4/4.5 Flash,
                 Qwen-Turbo, Gemini Flash-Lite Latest), and opaque auto-routers
                 (openrouter/free, kilo-auto/free, openai-fast).
  C     (30–54): Weak / opaque / unstable models — blocked from `auto:*` by default.
  BLOCK (0–29) : Toy <=4B, translation-only (`-mt-`, `hy-mt`), safety guards,
                 non-chat media/embed/decision models, deprecated `~` aliases,
                 known `sick` models, or user `blockedModelPatterns`.
"""
from __future__ import annotations

import fnmatch
import json
import re
from typing import Any

TIER_RANK: dict[str, int] = {
    "S": 4,
    "A": 3,
    "B": 2,
    "C": 1,
    "BLOCK": 0,
}

VALID_MIN_TIERS = ("S", "A", "B")

# Hard-blocked non-chat, translation-only, safety-guard, tiny <=4B, and known-broken patterns
_NON_CHAT_RE = re.compile(
    r"(whisper|embed|rerank|\bbge[-_]|tts|asr|speech|audio|lyria|stable-diffusion|flux|"
    r"seedream|seedance|cogvideo|video|image|moderation|prompt-guard|safeguard|qwen3guard|"
    r"orpheus|allam|summarise|ocr|3d|realtime|raven-1)",
    re.IGNORECASE,
)
_TRANSLATION_ONLY_RE = re.compile(
    r"(hunyuan-mt|hy-mt|\bmt[-_]?[0-9]|translate|translation|qwen-mt)",
    re.IGNORECASE,
)
_TINY_MODEL_RE = re.compile(
    r"(?:^|[-_:/])(?:0\.5b|0\.6b|0\.8b|1b|1\.5b|1\.7b|2b|3b|4b|e4b|bolt|micro|nano-1b|lfm-?3-1\.7b|lfm2-8b-a1b)(?:$|[-_:/])",
    re.IGNORECASE,
)
_KNOWN_SICK_RE = re.compile(
    r"(particle-1|scaledown/toolcall|clef-flash|solaria-3|qwen3\.5-0\.8b)",
    re.IGNORECASE,
)

# Variant modifiers that disqualify a model from S-tier (keeps S strictly flagship / >=100B+)
_NON_FLAGSHIP_MODIFIER_RE = re.compile(
    r"(?:^|[-_./:])(?:flash|flashx|lite|mini|nano|economy|turbo|lightning|fast|20b|24b|26b|27b|30b|31b|32b|35b)(?:$|[-_./:]|\d)",
    re.IGNORECASE,
)

# S-tier true frontier / flagship non-Flash models & >=100B+ behemoths
_S_TIER_RE = re.compile(
    r"(deepseek[-_./]v4(?:[-_.]?pro)?(?:$|[-_:.]|-\d{4})|deepseek-r1(?![-_]distill)(?![-_]0528-qwen3-8b)|"
    r"qwen3\.5-(?:397b|122b)|qwen3-(?:235b|coder-480b|coder-next)|qwen4-(?:122b|235b|397b|480b)|"
    r"glm[-_.]?5(?:[-_.]?[234])?(?:$|[-_:.]|-\d{6})|"
    r"kimi[-_.]?k3|minimax[-_.]?m[34](?:$|[-_.:]|-\d)|step[-_.]?5|"
    r"gemini-4|gemini-3\.[68][-_.]pro|"
    r"beam-contributor|beam-1\.0|intellect-4|"
    r"nemotron-3(?:\.5)?-(?:ultra|super)|gpt-oss-120b)",
    re.IGNORECASE,
)

# A-tier strong daily workhorses (next-gen Flash/Turbo + 24B–70B strong open models + enterprise workhorses)
_A_TIER_RE = re.compile(
    r"(deepseek[-_./]v4|deepseek-v3(?:-250324)?|"
    r"glm[-_.]?5|glm-4\.7-flash|"
    r"qwen4|qwen3\.[5678]|qwen3-32b|qwen-plus|qwen2[.-]?5-72b|"
    r"gemini-3\.[1568]-flash|gemini-3-flash|gemini-flash-latest|gemini-2\.5-flash|"
    r"gemma-4-(?:26b|31b)|gemma-3-27b|"
    r"minimax[-_.]?m[34]|minimax[-_.]?m2\.7|mimo-v2(?:\.[06])?-flash|hy4(?:\.1)?-flash|"
    r"longcat-2\.|longcat-flash-(?:chat|thinking)|"
    r"doubao-seed-2-[012]-(?:pro|turbo)|doubao-1-5-pro|coze-2-2-turbo|"
    r"nemotron-3\.5-lightning|nemotron-3-nano-omni|nemotron3-(?:omni|nano)|"
    r"llama-3[._]3-70b|llama-4-scout|mistral-small-(?:3|latest)|codestral|"
    r"command-a|north-mini-code|recursive/flint|flint-v1\.1|solar-mini-4|"
    r"ernie-4\.5|laguna-|sarvam-105b|typhoon-v2\.5-30b|sea-lion.*(?:27b|70b))",
    re.IGNORECASE,
)

# B-tier lightweight 7B–20B models, older-gen Flash/Lite, and opaque auto-routers
_B_TIER_RE = re.compile(
    r"(?:(?:^|[-_:/])(?:7b|8b|9b|12b|14b|20b)(?:$|[-_:/])|"
    r"^glm-4-flash$|^glm-4v-flash$|glm-4\.[56]v?-flash|glm-4-9b|glm-z1-9b|"
    r"qwen2\.5-7b|qwen3-8b|qwen3\.5-9b|^qwen-turbo$|"
    r"gemini-flash-lite-latest|^deepseek/deepseek-flash$|"
    r"llama-3\.1-8b|doubao-1-5-lite|doubao-seed-2-0-(?:lite|mini)|"
    r"trinity-mini|inkling-2-mini|longcat-flash-lite|^lite$|conatus-free|"
    r"sensenova-6\.8-flash-lite|open-mistral-nemo|"
    r"^openai-fast$|^openrouter/free$|^kilo-auto/free$|^big-pickle$)",
    re.IGNORECASE,
)

# Default patterns users can customize in settings.json (`blockedModelPatterns`)
DEFAULT_BLOCKED_MODEL_PATTERNS: list[str] = [
    "*hunyuan-mt*",
    "*hy-mt*",
    "*particle-1*",
    "*scaledown/toolcall*",
    "*nemotron-3.5-bolt*",
    "*safeguard*",
]


def matches_pattern_list(model_id: str, patterns: list[str] | None) -> str | None:
    mid = str(model_id or "").strip().lower()
    if not mid or not patterns:
        return None
    for pat in patterns:
        p = str(pat or "").strip().lower()
        if not p:
            continue
        if fnmatch.fnmatchcase(mid, p) or p in mid:
            return str(pat).strip()
    return None


def classify_model(
    model_id: str,
    *,
    provider_id: str = "",
    blocked_patterns: list[str] | None = None,
    claw_health: str = "",
) -> dict[str, Any]:
    """Return `{tier, score, rank, reason, blocked}` for any model ID."""
    mid = str(model_id or "").strip()
    pid = str(provider_id or "").strip().lower()
    if not mid:
        return {"tier": "C", "score": 40, "rank": 1, "reason": "未指定模型", "blocked": False}

    # 1. User / default explicit blacklist
    hit_pat = matches_pattern_list(mid, blocked_patterns)
    if hit_pat:
        return {
            "tier": "BLOCK",
            "score": 5,
            "rank": 0,
            "reason": f"命中黑名单规则 ({hit_pat})",
            "blocked": True,
        }

    # 2. Live ClawLabsAI sick flag
    if str(claw_health or "").strip().lower() in ("sick", "dead", "down", "broken"):
        return {
            "tier": "BLOCK",
            "score": 10,
            "rank": 0,
            "reason": f"全网探针标记异常 ({claw_health})",
            "blocked": True,
        }

    # 3. Hard non-chat / translation-only / toy <=4B / deprecated ~ aliases / known sick models
    if mid.startswith("~"):
        return {"tier": "BLOCK", "score": 12, "rank": 0, "reason": "上游已隐藏/废弃别名模型 (~)", "blocked": True}
    if _NON_CHAT_RE.search(mid):
        return {"tier": "BLOCK", "score": 10, "rank": 0, "reason": "非通用对话模型（审核/音视频/向量）", "blocked": True}
    if _TRANSLATION_ONLY_RE.search(mid):
        return {"tier": "BLOCK", "score": 15, "rank": 0, "reason": "专用翻译模型，不适合通用对话", "blocked": True}
    if _KNOWN_SICK_RE.search(mid):
        return {"tier": "BLOCK", "score": 15, "rank": 0, "reason": "已知不稳定/质量较差模型", "blocked": True}
    if _TINY_MODEL_RE.search(mid):
        return {"tier": "BLOCK", "score": 22, "rank": 0, "reason": "超小参数玩具模型 (≤4B)", "blocked": True}

    # 4. S-tier true flagship check (strictly excludes Flash / Turbo / Economy / Lite / Mini / <=35B variants)
    if _S_TIER_RE.search(mid) and not _NON_FLAGSHIP_MODIFIER_RE.search(mid):
        return {"tier": "S", "score": 94, "rank": 4, "reason": "真旗舰 / 超大参数 (≥100B+) 重器", "blocked": False}

    # 5. B-tier lightweight / older-gen Flash / opaque auto-routers BEFORE A-tier
    if _B_TIER_RE.search(mid):
        is_router = mid.lower() in ("openrouter/free", "kilo-auto/free", "openai-fast", "big-pickle")
        rsn = "不透明盲盒聚合路由（兜底用）" if is_router else "轻量 7B–20B 或上代 Flash（简单任务/兜底）"
        return {"tier": "B", "score": 65, "rank": 2, "reason": rsn, "blocked": False}

    # 6. A-tier strong daily workhorse (next-gen Flash/Turbo + 24B–70B)
    if _A_TIER_RE.search(mid):
        return {"tier": "A", "score": 83, "rank": 3, "reason": "主力高性价比模型（新一代 Flash / 24B–70B）", "blocked": False}

    # 7. Unknown newer model on trusted flagship provider defaults to A- (75), otherwise B (62)
    if pid in ("dashscope", "volcengine-ark", "tencent-tokenhub", "gemini", "nvidia-nim", "modelscope", "vercel-ai-gateway"):
        return {"tier": "A", "score": 75, "rank": 3, "reason": "主流平台通用模型", "blocked": False}
    return {"tier": "B", "score": 62, "rank": 2, "reason": "未分级通用模型", "blocked": False}


def is_model_allowed(
    model_id: str,
    *,
    min_tier: str = "A",
    provider_id: str = "",
    blocked_patterns: list[str] | None = None,
    claw_health: str = "",
) -> bool:
    info = classify_model(
        model_id,
        provider_id=provider_id,
        blocked_patterns=blocked_patterns,
        claw_health=claw_health,
    )
    if info["blocked"]:
        return False
    req_rank = TIER_RANK.get(str(min_tier or "A").strip().upper(), 3)
    return int(info["rank"]) >= req_rank


def rank_models_for_account(
    models: list[str],
    *,
    provider_id: str = "",
    min_tier: str = "A",
    blocked_patterns: list[str] | None = None,
    allow_fallback_to_b: bool = False,
) -> list[str]:
    """Filter & sort models by quality tier (S > A > B), strictly dropping BLOCK/C."""
    scored: list[tuple[int, int, int, str]] = []
    req_rank = TIER_RANK.get(str(min_tier or "A").strip().upper(), 3)
    for idx, m in enumerate(models or []):
        ms = str(m or "").strip()
        if not ms:
            continue
        info = classify_model(ms, provider_id=provider_id, blocked_patterns=blocked_patterns)
        if info["blocked"] or info["rank"] <= 1:
            continue
        scored.append((int(info["rank"]), int(info["score"]), -idx, ms))

    passing = [x for x in scored if x[0] >= req_rank]
    if not passing and allow_fallback_to_b:
        passing = [x for x in scored if x[0] >= TIER_RANK["B"]]
    # Preserve the account's verified fast model order (defaultModel first) among models passing the quality gate!
    passing.sort(key=lambda x: -x[2])
    return [x[3] for x in passing]


# ─────────────────────────────────────────────────────────────────────────────
# Lightweight 3-in-1 Quality Probe (used by Discovery Engine before onboarding)
# ─────────────────────────────────────────────────────────────────────────────

QUALITY_PROBE_PROMPT = (
    'Compute 9 + 8 and output ONLY a single-line valid JSON object with no extra text: '
    '{"ok":true,"ans":17}'
)

_SPAM_OUTPUT_RE = re.compile(
    r"(<html|<!doctype|cloudflare|access denied|upgrade to pro|buy credits|sponsored by)",
    re.IGNORECASE,
)


def evaluate_quality_probe_reply(reply_text: str) -> tuple[bool, int, str]:
    """Verify instruction-following, arithmetic accuracy (17), and valid JSON formatting.
    Returns `(passed, quality_score_0_100, reason)`.
    """
    txt = str(reply_text or "").strip()
    if not txt:
        return False, 0, "空回复"
    if _SPAM_OUTPUT_RE.search(txt):
        return False, 0, "疑似广告或错误页"

    # Extract JSON object even if wrapped in code fences or preceded by brief reasoning
    cleaned = re.sub(r"```(?:json)?\s*([\s\S]*?)```", r"\1", txt, flags=re.IGNORECASE).strip()
    m = re.search(r"\{[^{}]*\}", cleaned)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and obj.get("ok") is True and str(obj.get("ans")).strip() == "17":
                # Pure clean JSON gets 95; JSON with brief extra chatter gets 84
                clean_bonus = 95 if len(cleaned) <= 45 else 84
                return True, clean_bonus, "通过指令+算术+JSON质检"
            return False, 35, f"JSON结果错误: {m.group(0)[:60]}"
        except Exception:
            pass

    # Fallback check if a reasoning model ran out of max_tokens inside thought text before JSON
    if '"ans":17' in txt.replace(" ", "") or '"ans": 17' in txt:
        return True, 78, "通过基础推理质检"
    return False, 25, f"未按要求输出合法JSON ({txt[:50]})"

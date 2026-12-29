#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Model Quality Classifier, Filter & Probe Gate
====================================================================
Single source of truth for rating free LLM models into transparent quality tiers
so weak/toy/translation-only/sick models never pollute `auto:*` routes or enter
the pool via continuous discovery.

Tiers (ordered high -> low):
  S     (88–99): Frontier / flagship free models (DeepSeek V4/V4.1, Qwen 4 / 3.8,
                 GLM 5.3/5.4, Kimi K3, MiniMax M3/M4, Gemini 3.6+, Gemma 4 31B,
                 Beam 501B, Nemotron 3 Ultra/Super, GPT-OSS 120B, Step-5, Hy4)
  A     (74–87): Strong daily workhorses (Gemini 3.1/3.5 Flash-Lite, Gemma 4 26B,
                 Nemotron 3.5 Lightning / Nano-Omni 30B, Qwen 3.5/3.6 27B–35B,
                 GLM 4.5/4.7 Flash, Flint v1.1, Solar-Mini 4.5, Llama 3.3 70B / 4,
                 GPT-OSS 20B, Mistral Small 3, Command-A, Qwen Plus/Turbo)
  B     (55–73): Lightweight 7B–14B / older models (Qwen3-8B, GLM-4-9B, GLM-Z1-9B,
                 Qwen2.5-7B, Llama 3.1 8B, GLM-4-Flash) — allowed only when
                 `minModelQualityTier == "B"` or as last-resort fallback.
  C     (30–54): Weak / opaque / unstable models — blocked from `auto:*` by default.
  BLOCK (0–29) : Toy <=4B, translation-only (`-mt-`, `hy-mt`), safety guards,
                 non-chat media/embed/decision models, known `sick` models, or
                 user `blockedModelPatterns` — strictly excluded from ALL auto routes
                 and from continuous discovery auto-enrollment.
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

# S-tier frontier / flagship models
_S_TIER_RE = re.compile(
    r"(deepseek[-_./]v4|deepseek-r1(?![-_]distill)(?![-_]0528-qwen3-8b)|"
    r"qwen4|qwen3\.8|qwen3\.5-397b|qwen3\.5-122b|qwen3-235b|"
    r"glm[-_.]?5(?:\.[234])?|kimi[-_.]?k3|minimax[-_.]?m[34]|"
    r"gemini-3\.[68]|gemini-4|gemma-4-31b|"
    r"beam-contributor|beam-1\.0|nemotron-3-ultra|nemotron-3-super|nemotron-3\.5-super|"
    r"gpt-oss-120b|step-5|intellect-4|mimo-v2\.6|longcat-2\.|doubao-seed-2-2|hy4(?:\.1)?(?:-flash)?(?:$|[-_:])|"
    r"qwen3-coder-next|deepseek-v3(?:-250324)?)",
    re.IGNORECASE,
)

# A-tier strong daily workhorses
_A_TIER_RE = re.compile(
    r"(gemini-3\.[15]-flash|gemini-3-flash|gemini-flash|gemini-2\.5-flash|"
    r"gemma-4-26b|gemma-3-27b|nemotron-3\.5-lightning|nemotron-3-nano-omni|nemotron3-omni|nemotron3-nano|"
    r"qwen3\.7|qwen3\.6-(?:27b|35b)|qwen3\.5-(?:27b|35b)|qwen3-32b|qwen-plus|qwen-turbo|qwen2[.-]?5-72b|"
    r"glm-4\.[57]-flash|glm-4\.6v-flash|recursive/flint|solar-mini-4|"
    r"longcat-flash-(?:chat|thinking)|ernie-4\.5|minimax[-_.]?m2\.7|mimo-v2(?:\.0)?-flash|"
    r"llama-3[._]3-70b|llama-4-scout|gpt-oss-20b|mistral-small-(?:3|latest)|codestral|command-a|north-mini-code|"
    r"coze-2-2-turbo|doubao-1-5-pro|doubao-seed-2-[01]-(?:pro|turbo)|"
    r"laguna-|sarvam-105b|typhoon-v2\.5-30b|sea-lion.*(?:27b|70b)|"
    r"deepseek/deepseek-flash|openai-fast|kilo-auto/free|openrouter/free|big-pickle)",
    re.IGNORECASE,
)

# B-tier lightweight 7B–14B / older models
_B_TIER_RE = re.compile(
    r"(?:(?:^|[-_:/])(?:7b|8b|9b|12b|14b)(?:$|[-_:/])|"
    r"^glm-4-flash$|^glm-4v-flash$|glm-4-9b|glm-z1-9b|qwen2\.5-7b|qwen3-8b|qwen3\.5-9b|"
    r"llama-3\.1-8b|doubao-1-5-lite|doubao-seed-2-0-lite|doubao-seed-2-0-mini|"
    r"trinity-mini|longcat-flash-lite|^lite$|conatus-free|sensenova-6\.8-flash-lite|open-mistral-nemo)",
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

    # 3. Hard non-chat / translation-only / toy <=4B / known sick models
    if _NON_CHAT_RE.search(mid):
        return {"tier": "BLOCK", "score": 10, "rank": 0, "reason": "非通用对话模型（审核/音视频/向量）", "blocked": True}
    if _TRANSLATION_ONLY_RE.search(mid):
        return {"tier": "BLOCK", "score": 15, "rank": 0, "reason": "专用翻译模型，不适合通用对话", "blocked": True}
    if _KNOWN_SICK_RE.search(mid):
        return {"tier": "BLOCK", "score": 15, "rank": 0, "reason": "已知不稳定/质量较差模型", "blocked": True}
    if _TINY_MODEL_RE.search(mid):
        return {"tier": "BLOCK", "score": 22, "rank": 0, "reason": "超小参数玩具模型 (≤4B)", "blocked": True}

    # 4. S-tier flagship check (check B-tier exception like DeepSeek-R1-0528-Qwen3-8B already excluded by negative lookahead)
    if _S_TIER_RE.search(mid):
        return {"tier": "S", "score": 93, "rank": 4, "reason": "旗舰/准旗舰主力模型", "blocked": False}

    # 5. B-tier lightweight check BEFORE generic A-tier so 7B/8B/9B models stay cleanly in B
    if _B_TIER_RE.search(mid):
        return {"tier": "B", "score": 64, "rank": 2, "reason": "轻量 7B–9B 模型（仅适合简单任务/兜底）", "blocked": False}

    # 6. A-tier strong daily workhorse
    if _A_TIER_RE.search(mid):
        # Slightly lower score for opaque auto-routers so deterministic named models win ties
        sc = 77 if mid.lower() in ("openrouter/free", "kilo-auto/free", "openai-fast") else 83
        rsn = "官方免费路由/聚合模型" if sc == 77 else "主力高性价比模型"
        return {"tier": "A", "score": sc, "rank": 3, "reason": rsn, "blocked": False}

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

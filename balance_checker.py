#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Real Live Balance / Quota Checker, Key Auto-Detector & AI Manifest
=========================================================================================
Queries REAL provider balance/quota APIs (OpenRouter /api/v1/key & /credits,
DeepSeek /user/balance, Moonshot /v1/users/me/balance, SiliconFlow /v1/user/info,
HuggingFace /api/whoami-v2) + inspects HTTP x-ratelimit-* headers & live chat
health so beginners and AI agents see ground-truth remaining free quotas.
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import alerts
import gateway_engine
import pool_store

# Plain-Chinese beginner guides for getting a free API Key from each provider
PROVIDER_GUIDES: dict[str, dict[str, str]] = {
    "modelscope": {
        "shortPitch": "每天 2,000 次免费 · 国内直连免代理 · Qwen / DeepSeek",
        "loginSteps": "点「去官网」用支付宝/淘宝登录 → 页面直接复制 Access Token → 粘贴回来点授权",
        "keyHint": "一般以 ms- 开头",
    },
    "nvidia-nim": {
        "shortPitch": "85+ 开源大模型免费调 · 免绑卡 · 40 次/分钟",
        "loginSteps": "点「去官网」邮箱注册登录 NVIDIA → 点 Generate API Key → 复制粘贴回来",
        "keyHint": "一般以 nvapi- 开头",
    },
    "groq": {
        "shortPitch": "LPU 超快推理免费层 · 1,000 次/天 · 免绑卡",
        "loginSteps": "点「去官网」用 Google/GitHub 登录 Groq → 点 Create API Key → 复制粘贴回来",
        "keyHint": "一般以 gsk_ 开头",
    },
    "openrouter": {
        "shortPitch": "15+ 顶级 :free 免费模型（Gemma 4 / GLM 5.3 / Nemotron）",
        "loginSteps": "点「去官网」登录 OpenRouter → Create Key（免费 50 次/天，充过 $10 解锁 1,000 次/天）",
        "keyHint": "一般以 sk-or-v1- 开头",
    },
    "zhipu": {
        "shortPitch": "GLM-4-Flash / 4.5-Flash / CogVideoX-Flash 永久免费 · 国内直连",
        "loginSteps": "点「去官网」手机号登录智谱 BigModel → 添加新的 API Key → 复制粘贴回来",
        "keyHint": "格式类似 32位字符.密钥后缀",
    },
    "siliconflow": {
        "shortPitch": "国内直连 · Qwen/GLM/DeepSeek 开源模型永久免费 + 新人赠金",
        "loginSteps": "点「去官网」手机号登录硅基流动 → 新建 API 密钥 → 复制粘贴回来",
        "keyHint": "一般以 sk- 开头",
    },
    "gemini": {
        "shortPitch": "Google 官方 Gemini Flash 免费层 · 1M 超长上下文 · 免绑卡",
        "loginSteps": "点「去官网」登录 Google AI Studio → 点 Create API Key → 复制粘贴回来",
        "keyHint": "一般以 AIza 开头",
    },
    "dashscope": {
        "shortPitch": "阿里云百炼 · 新模型各送 100 万免费 Token · 国内直连",
        "loginSteps": "点「去官网」支付宝/阿里云登录百炼 → 创建我的 API-KEY → 复制粘贴回来",
        "keyHint": "一般以 sk- 开头",
    },
    "volcengine-ark": {
        "shortPitch": "火山方舟 · 每个主力模型送 50 万免费 Token · 国内直连",
        "loginSteps": "点「去官网」登录火山方舟 → API Key 管理里创建 Key 并开通模型 → 粘贴回来",
        "keyHint": "一般以 ark- 或 UUID 格式",
    },
    "tencent-tokenhub": {
        "shortPitch": "腾讯云 TokenHub · 70+ 模型大额免费体验 · 600 RPM 国内直连",
        "loginSteps": "点「去官网」登录腾讯云 TokenHub → 开通管理一键领免费资源 → 复制 API Key 粘贴回来",
        "keyHint": "一般以 sk- 开头",
    },
    "mistral": {
        "shortPitch": "Mistral 官方免费 Experiment 计划 · 含编程模型 Codestral",
        "loginSteps": "点「去官网」注册 Mistral → 选择 Experiment 免费档 → 生成 API Key 粘贴回来",
        "keyHint": "32位字母数字密钥",
    },
    "cerebras": {
        "shortPitch": "芯片级极速免费推理 · Llama / Qwen 高吞吐",
        "loginSteps": "点「去官网」登录 Cerebras Cloud → API Keys 生成密钥 → 粘贴回来",
        "keyHint": "一般以 csk- 开头",
    },
    "opencode-zen": {
        "shortPitch": "20+ 免费编程与推理模型 · 免绑卡",
        "loginSteps": "点「去官网」登录 OpenCode → 获取免费 API Key → 粘贴回来",
        "keyHint": "复制官方密钥粘贴即可",
    },
    "huggingface": {
        "shortPitch": "HuggingFace 开源模型推理账号",
        "loginSteps": "点「去官网」登录 HF → New Token（勾选 Inference）→ 复制粘贴回来",
        "keyHint": "一般以 hf_ 开头",
    },
    "deepseek": {
        "shortPitch": "DeepSeek 官方 · 微信/支付宝 ¥10 起充 · 性价比极高",
        "loginSteps": "点「去充值 / 官网」微信支付宝充 ¥10 → 创建 API Key → 粘贴回来即可作为兜底付费通道",
        "keyHint": "一般以 sk- 开头",
    },
    "moonshot": {
        "shortPitch": "Kimi 官方 · 微信/支付宝直充 · 长上下文主力",
        "loginSteps": "点「去充值 / 官网」登录后创建 API Key → 粘贴回来即可实时查询余额并接入",
        "keyHint": "一般以 sk- 开头",
    },
    "blockrun": {
        "shortPitch": "免注册免 Key 匿名免费池 · 含 Nemotron 3.5 / 3 Ultra",
        "loginSteps": "无需注册，系统已自动以 no-key 免密模式接入",
        "keyHint": "免 Key（填 no-key 即可）",
    },
    "pollinations": {
        "shortPitch": "免注册免 Key 匿名免费池 · Nemotron 3.5 30B",
        "loginSteps": "无需注册，系统已自动以 no-key 免密模式接入（45秒/次温和轮转）",
        "keyHint": "免 Key（填 no-key 即可）",
    },
    "amd-token-factory": {
        "shortPitch": "AMD 中国开发者平台 · 国内直连免绑卡每日免费额度",
        "loginSteps": "点「去官网」登录 AMD 中国站 → Token Factory 复制 API Key → 粘贴授权",
        "keyHint": "sk- 或 amd- 开头",
    },
    "iflytek-spark": {
        "shortPitch": "讯飞星火 Spark Lite · 国内直连永久免费",
        "loginSteps": "点「去官网」登录讯飞开放平台 → Spark Lite 复制 APIPassword → 粘贴授权",
        "keyHint": "APIPassword 字符串",
    },
    "sensenova": {
        "shortPitch": "商汤日日新 · 国内直连低延迟免费层",
        "loginSteps": "点「去官网」登录商汤开放平台 → 创建 API Key → 粘贴授权",
        "keyHint": "API Key 字符串",
    },
    "aihubmix": {
        "shortPitch": "36+ 免费编程/推理模型（-free 专区）· 免绑卡",
        "loginSteps": "点「去官网」邮箱或 GitHub 登录 → 令牌页新建 Key → 粘贴授权（只调 -free 模型）",
        "keyHint": "一般以 sk- 开头",
    },
    "vaaya": {
        "shortPitch": "每天 20 万 Token 永久免费 · 免绑卡 · DeepSeek/Gemma 4",
        "loginSteps": "点「去官网」免绑卡注册 → 生成免费 API Key → 粘贴授权",
        "keyHint": "vaaya_ 或 sk- 开头",
    },
    "runcrate": {
        "shortPitch": "GitHub 一键登录免绑卡 · DeepSeek V4.1 / GLM 5.3 / Qwen 3.8",
        "loginSteps": "点「去官网」用 GitHub 登录 → API Keys 生成 rc_live_ 密钥 → 粘贴回来自动识别",
        "keyHint": "以 rc_live_ 开头",
    },
    "cohere": {
        "shortPitch": "Cohere 官方免绑卡 Trial Key · 每月 1,000 次免费",
        "loginSteps": "点「去官网」登录 Cohere Dashboard → 复制默认 Trial API Key → 粘贴授权",
        "keyHint": "40位字母数字 Trial Key",
    },
    "inferaft": {
        "shortPitch": "Inferaft 每日 1,000 万免费 Token · DeepSeek V4.1 Flash",
        "loginSteps": "点「去官网」Google/GitHub 登录 → Dashboard/Keys 新建 Key → 粘贴授权（仅调 deepseek-v4.1-flash）",
        "keyHint": "一般以 rl_ 开头",
    },
    "longcat": {
        "shortPitch": "美团 LongCat 国内直连 · 1M 上下文全模态 · 每日刷新",
        "loginSteps": "点「去官网」美团登录并完成实名 → API Keys 新建 Key → 粘贴回来自动识别",
        "keyHint": "一般以 ak_ 开头",
    },
    "crowllm": {
        "shortPitch": "GitHub 一键免卡 · 5 款 S/A 级 :free 开源大模型",
        "loginSteps": "点「去官网」GitHub 一键登录 → 完成引导复制 API Key → 粘贴授权（仅调 :free 模型）",
        "keyHint": "48位字母数字密钥",
    },
    "inferall": {
        "shortPitch": "Google 一键免卡 · 每日 25 次永久免费 NVIDIA NIM 开源模型",
        "loginSteps": "点「去官网」Google 登录 → Dashboard 新建 Key → 粘贴回来自动识别（仅调 $0 NIM 开源模型）",
        "keyHint": "一般以 ifu_ 开头",
    },
    "bazaarlink": {
        "shortPitch": "GitHub 一键免卡 · :free 零元专区（Beam 501B / Qwen 3.7 / DeepSeek）",
        "loginSteps": "点「去官网」GitHub 登录 → API Keys 点建立密钥 → 粘贴回来自动识别（仅调 :free 模型）",
        "keyHint": "一般以 sk-bl- 开头",
    },
    "orcarouter": {
        "shortPitch": "GitHub 一键免卡 · DeepSeek V4.1 Flash / GLM 5.3 Flash 免费旗舰路由",
        "loginSteps": "点「去官网」GitHub 登录 → Console API Keys 复制初始 Key → 粘贴回来自动识别（仅调 -free 模型）",
        "keyHint": "一般以 sk-orca- 开头",
    },
    "meganova": {
        "shortPitch": "Google 一键免卡 · Tier 1 每日 50 次 / 60 RPM 免费额度",
        "loginSteps": "点「去官网」Google 登录 → API Keys 生成新 Key → 粘贴授权（已隔离付费模型）",
        "keyHint": "一般以 sk- 开头",
    },
    "opper": {
        "shortPitch": "GitHub 一键免卡 · Gemma 4 26B MoE 零元可用路由",
        "loginSteps": "点「去官网」GitHub 登录 → Settings / API Keys 创建 Inference Key → 粘贴回来自动识别",
        "keyHint": "一般以 op- 开头",
    },
    "supertoken": {
        "shortPitch": "SuperToken 免费池（2 亿/天公共池或个人免费 Key）· DeepSeek V4.1 / MiniMax",
        "loginSteps": "可直接用官网 /en/free/ 公共池 Key，或登录后生成个人 st_ Key 粘贴替换",
        "keyHint": "一般以 st_ 开头",
    },
    "tokenrouter": {
        "shortPitch": "TokenRouter 自建推理免费旗舰 · DeepSeek V4.1 Flash 1214 Free（ZDR 零留存）",
        "loginSteps": "点「去官网」登录 TokenRouter → Console API Keys 创建 Key → 粘贴授权（仅调 deepseek-v4.1-flash-1214-free）",
        "keyHint": "一般以 sk- 开头（默认 30 天有效期）",
    },
}


def detect_provider_from_key(api_key: str) -> str | None:
    """Auto-detect providerId from common API key prefixes/shapes."""
    k = (api_key or "").strip()
    if not k:
        return None
    if k.startswith("sk-or-v1-") or k.startswith("sk-or-"):
        return "openrouter"
    if k.startswith("sk-ws-"):
        return "dashscope"
    if k.startswith("pk-"):
        return "siliconflow"
    if k.startswith("gsk_"):
        return "groq"
    if k.startswith("nvapi-"):
        return "nvidia-nim"
    if k.startswith("hf_"):
        return "huggingface"
    if k.startswith("AIza") or k.startswith("AQ."):
        return "gemini"
    if k.startswith("ms-"):
        return "modelscope"
    if k.startswith("csk-"):
        return "cerebras"
    if k.startswith("ark-"):
        return "volcengine-ark"
    if k.startswith("rc_live_"):
        return "runcrate"
    if k.startswith("rc-"):
        return "amd-token-factory"
    if k.startswith("vaaya_"):
        return "vaaya"
    if k.startswith("vck_"):
        return "vercel-ai-gateway"
    if k.startswith("mstrl_"):
        return "mistral"
    if k.startswith(("cfut_", "cfat_")):
        return "cloudflare-workers-ai"
    if k.startswith("rl_"):
        return "inferaft"
    if k.startswith("ak_"):
        return "longcat"
    if k.startswith("ifu_"):
        return "inferall"
    if k.startswith("sk-bl-"):
        return "bazaarlink"
    if k.startswith("sk-orca-"):
        return "orcarouter"
    if k.startswith("op-"):
        return "opper"
    if k.startswith("st_"):
        return "supertoken"
    if re.match(r"^[0-9a-fA-F]{32}\.[A-Za-z0-9_-]{8,}$", k):
        return "zhipu"
    return None


def _http_get_json(url: str, api_key: str, timeout: int = 12) -> tuple[int, dict[str, Any], dict[str, str], str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "TokenSpring/1.0",
    }
    key_clean = str(api_key or "").strip()
    if key_clean and key_clean.lower() not in ("no-key", "none", "keyless"):
        headers["Authorization"] = f"Bearer {key_clean}"
    req = urllib.request.Request(url, headers=headers)
    opener = gateway_engine._opener_for_url(url)
    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return int(resp.status), data if isinstance(data, dict) else {"raw": data}, hdrs, ""
    except urllib.error.HTTPError as he:
        try:
            body = he.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            body = str(he.reason)
        return int(he.code), {}, {}, f"HTTP {he.code}: {body}"
    except Exception as exc:
        return 0, {}, {}, str(exc)[:180]


def _check_openrouter_balance(acc: dict[str, Any]) -> dict[str, Any]:
    st_k, dk, _, err_k = _http_get_json("https://openrouter.ai/api/v1/key", acc["apiKey"])
    st_c, dc, _, _ = _http_get_json("https://openrouter.ai/api/v1/credits", acc["apiKey"])
    if st_k != 200:
        return {
            "checked": True,
            "source": "OpenRouter 官方接口",
            "headline": f"授权校验失败 ({st_k or '网络错误'})",
            "detail": err_k,
            "isFreeAvailable": False,
            "checkedAt": pool_store.iso_now(),
        }
    kd = dk.get("data") or {}
    cd = dc.get("data") or {}
    free_req = kd.get("free_model_daily_requests") or {}
    used = int(free_req.get("used") or 0)
    limit = int(free_req.get("limit") or (50 if kd.get("is_free_tier") else 1000))
    rem = int(free_req.get("remaining") if free_req.get("remaining") is not None else max(0, limit - used))
    pct = max(0, min(100, int(round((rem / max(1, limit)) * 100))))

    tot_cred = float(cd.get("total_credits") or 0.0)
    tot_use = float(cd.get("total_usage") or 0.0)
    paid_rem = max(0.0, tot_cred - tot_use)
    tier_note = f"已累计充 ${tot_cred:g} 解锁每日 {limit} 次免费" if limit >= 1000 else f"免费档每日 {limit} 次（充 $10 可解锁 1,000 次/天）"
    return {
        "checked": True,
        "source": "OpenRouter 官方接口",
        "headline": f"今日免费剩 {rem} / {limit} 次",
        "detail": f"{tier_note} · 付费余额 ${paid_rem:.2f} · 今日已用 {used} 次",
        "remaining": rem,
        "limit": limit,
        "used": used,
        "unit": "次/天",
        "remainingPct": pct,
        "paidBalance": round(paid_rem, 2),
        "paidCurrency": "USD",
        "hasPaidBalance": paid_rem > 0.01,
        "isFreeAvailable": rem > 0,
        "checkedAt": pool_store.iso_now(),
    }


def _check_deepseek_balance(acc: dict[str, Any]) -> dict[str, Any]:
    st, d, _, err = _http_get_json("https://api.deepseek.com/user/balance", acc["apiKey"])
    if st != 200:
        return {"checked": True, "source": "DeepSeek 余额接口", "headline": f"查询失败 ({st})", "detail": err, "isFreeAvailable": False, "checkedAt": pool_store.iso_now()}
    avail = bool(d.get("is_available"))
    infos = d.get("balance_infos") or []
    parts = []
    tot_num = 0.0
    grant_num = 0.0
    curr = "CNY"
    for info in infos:
        curr = str(info.get("currency") or "CNY")
        tb = float(info.get("total_balance") or 0)
        gb = float(info.get("granted_balance") or 0)
        tot_num += tb
        grant_num += gb
        sym = "¥" if curr == "CNY" else "$"
        parts.append(f"总余额 {sym}{tb:.2f}（赠金 {sym}{gb:.2f}）")
    sym = "¥" if curr == "CNY" else "$"
    return {
        "checked": True,
        "source": "DeepSeek 余额接口",
        "headline": f"余额 {sym}{tot_num:.2f}" + (" · 可用" if avail else " · 余额不足"),
        "detail": "；".join(parts) if parts else ("账号可用" if avail else "当前余额为 0，暂不可调用"),
        "remaining": round(tot_num, 2),
        "limit": max(10.0, round(tot_num, 2)) if tot_num > 0 else 10.0,
        "unit": sym,
        "remainingPct": 100 if (avail and tot_num > 0) else 0,
        "paidBalance": round(tot_num, 2),
        "paidCurrency": curr,
        "hasPaidBalance": avail and tot_num > 0.01,
        "isFreeAvailable": avail and tot_num > 0,
        "checkedAt": pool_store.iso_now(),
    }


def _check_moonshot_balance(acc: dict[str, Any]) -> dict[str, Any]:
    st, d, _, err = _http_get_json("https://api.moonshot.cn/v1/users/me/balance", acc["apiKey"])
    if st != 200:
        return {"checked": True, "source": "Kimi 余额接口", "headline": f"查询失败 ({st})", "detail": err, "isFreeAvailable": False, "checkedAt": pool_store.iso_now()}
    dd = d.get("data") or {}
    avail = float(dd.get("available_balance") or 0)
    voucher = float(dd.get("voucher_balance") or 0)
    cash = float(dd.get("cash_balance") or 0)
    return {
        "checked": True,
        "source": "Kimi 余额接口",
        "headline": f"可用余额 ¥{avail:.2f}" + (" · 可用" if avail > 0 else " · 余额不足"),
        "detail": f"代金券 ¥{voucher:.2f} · 现金 ¥{cash:.2f}",
        "remaining": round(avail, 2),
        "limit": max(15.0, round(avail, 2)) if avail > 0 else 15.0,
        "unit": "¥",
        "remainingPct": 100 if avail > 0 else 0,
        "paidBalance": round(avail, 2),
        "paidCurrency": "CNY",
        "hasPaidBalance": avail > 0.01,
        "isFreeAvailable": avail > 0,
        "checkedAt": pool_store.iso_now(),
    }


def _check_siliconflow_balance(acc: dict[str, Any]) -> dict[str, Any] | None:
    st, d, _, err = _http_get_json("https://api.siliconflow.cn/v1/user/info", acc["apiKey"])
    if st in (0, 404, 410):
        # SiliconFlow deprecated /v1/user/info in 2026 (HTTP 410 code 20092) or closed connection; fall back to live chat probe
        return None
    if st != 200:
        return {"checked": True, "source": "硅基流动余额接口", "headline": f"查询失败 ({st})", "detail": err, "isFreeAvailable": False, "checkedAt": pool_store.iso_now()}
    dd = d.get("data") or {}
    tot = float(dd.get("totalBalance") or 0)
    gift = float(dd.get("balance") or 0)
    charge = float(dd.get("chargeBalance") or 0)
    return {
        "checked": True,
        "source": "硅基流动余额接口",
        "headline": f"余额 ¥{tot:.2f} + 开源模型永久免费",
        "detail": f"赠送余额 ¥{gift:.2f} · 充值余额 ¥{charge:.2f} · 开源 7B/9B 模型 0 元畅调",
        "remaining": round(tot, 2),
        "limit": max(14.0, round(tot, 2)),
        "unit": "¥",
        "remainingPct": 100,
        "paidBalance": round(tot, 2),
        "paidCurrency": "CNY",
        "hasPaidBalance": tot > 0.01,
        "isFreeAvailable": True,
        "checkedAt": pool_store.iso_now(),
    }


def _check_hf_balance(acc: dict[str, Any]) -> dict[str, Any]:
    st, d, _, err = _http_get_json("https://huggingface.co/api/whoami-v2", acc["apiKey"])
    if st != 200:
        return {"checked": True, "source": "HuggingFace 账号接口", "headline": f"Token 无效 ({st})", "detail": err, "isFreeAvailable": False, "checkedAt": pool_store.iso_now()}
    uname = str(d.get("name") or d.get("fullname") or "HF用户")
    is_pro = bool(d.get("isPro"))
    can_pay = bool(d.get("canPay"))
    mode = str(d.get("billingMode") or "free")
    return {
        "checked": True,
        "source": "HuggingFace 账号接口",
        "headline": f"账号 @{uname}（{'PRO' if is_pro else '免费档'}）",
        "detail": f"计费模式：{mode} · {'支持付费用量' if can_pay else '免费月额用完后需充 prepaid'}",
        "remaining": None,
        "limit": None,
        "unit": "账号",
        "remainingPct": 100 if is_pro else 50,
        "isFreeAvailable": True,
        "checkedAt": pool_store.iso_now(),
    }


_NON_CHAT_MODEL_RE = re.compile(
    r"(seedream|seedance|image|video|audio|tts|asr|embed|rerank|realtime|whisper|3d|texture|polygen|moderation|speech|omni-.*realtime|cogvideo)",
    re.IGNORECASE,
)


def _discover_candidate_models(acc: dict[str, Any], *, exclude_models: set[str] | None = None) -> list[str]:
    """Fetch live /models from provider + preset fallbacks, prioritized for fast free chat models."""
    pid = acc["providerId"]
    preset = pool_store.PRESET_BY_ID.get(pid) or {}
    cur = str(acc.get("defaultModel") or "").strip()
    now_ts = time.time()
    ex_map = acc.get("exhaustedModels") if isinstance(acc.get("exhaustedModels"), dict) else {}
    seen: set[str] = {m for m, until in ex_map.items() if float(until or 0.0) > now_ts}
    if cur:
        seen.add(cur)
    if exclude_models:
        seen.update(str(m).strip() for m in exclude_models if str(m).strip())
    ordered: list[str] = []

    def _add(mid: str) -> None:
        m = (mid or "").strip()
        if not m or m in seen or _NON_CHAT_MODEL_RE.search(m):
            return
        if pid == "openrouter" and not m.endswith(":free"):
            return
        seen.add(m)
        ordered.append(m)

    for m in acc.get("models") or []:
        _add(str(m))
    for m in preset.get("freeModels") or []:
        _add(str(m))

    # Query live /models endpoint (read-only) to auto-adapt to 2026+ model renames/deprecations
    base = str(acc.get("baseUrl") or "").rstrip("/")
    live_ids: list[str] = []
    if pid == "gemini":
        st, d, _, _ = _http_get_json(f"https://generativelanguage.googleapis.com/v1beta/models?key={acc['apiKey']}", acc["apiKey"], timeout=10)
        if st == 200:
            for item in d.get("models") or []:
                if isinstance(item, dict) and "generateContent" in (item.get("supportedGenerationMethods") or []):
                    live_ids.append(str(item.get("name") or "").replace("models/", ""))
    elif base:
        st, d, _, _ = _http_get_json(f"{base}/models", acc["apiKey"], timeout=10)
        if st == 200:
            for item in d.get("data") or []:
                if isinstance(item, dict) and item.get("id"):
                    live_ids.append(str(item["id"]))

    def _rank(mid: str) -> tuple[int, int, str]:
        low = mid.lower()
        score = 50
        if ":free" in low:
            score -= 30
        if any(k in low for k in ("flash-lite", "flash-economy", "flashx", "flash", "lite", "mini", "turbo")):
            score -= 20
        if any(k in low for k in ("deepseek", "qwen", "glm", "hy4", "doubao", "gemini-3", "llama")):
            score -= 10
        if "preview" in low or "exp" in low:
            score += 5
        return (score, len(mid), mid)

    for m in sorted([x for x in live_ids if not _NON_CHAT_MODEL_RE.search(x)], key=_rank):
        _add(m)
    return ordered[:12]


def classify_probe_error(status_code: int, err_text: str, provider_id: str = "") -> dict[str, Any]:
    """Accurately classify upstream HTTP/network errors into human diagnosis, backoff base, and action URL."""
    st = int(status_code or 0)
    err_s = str(err_text or "")
    low = err_s.lower()
    preset = pool_store.PRESET_BY_ID.get(provider_id) or {}
    billing = pool_store.get_provider_billing(provider_id)
    portal_url = str(preset.get("portalUrl") or "")
    recharge_url = str(billing.get("rechargeUrl") or portal_url)

    if st == 401 or "invalid api key" in low or "unauthorized" in low or "authentication" in low:
        return {
            "category": "auth_invalid",
            "shortLabel": "API Key 无效或已吊销",
            "isHardFailure": True,
            "backoffBaseSec": 3600,
            "backoffMaxSec": 86400,
            "actionUrl": portal_url,
        }
    # Treat transient per-minute/per-IP free-tier rate limits that return HTTP 402 (e.g. Pollinations FREE_LIMIT / Retry after)
    # as rate_limited rather than permanently exhausted!
    if st == 402 and any(k in low for k in ("free_limit", "retry after", "every 45 seconds", "rate limit")):
        return {
            "category": "rate_limited",
            "shortLabel": "免费匿名频控(稍后自动恢复)",
            "isHardFailure": False,
            "backoffBaseSec": 90,
            "backoffMaxSec": 1800,
            "actionUrl": "",
        }
    if st == 402 or "pre-paid" in low or "insufficient" in low or "quota exceeded" in low or "out of credits" in low or "余额不足" in err_s:
        return {
            "category": "quota_exhausted",
            "shortLabel": "余额/免费额已耗尽",
            "isHardFailure": True,
            "backoffBaseSec": 7200,
            "backoffMaxSec": 86400,
            "actionUrl": recharge_url,
        }
    if st == 403 or "403" in err_s:
        if any(k in low for k in ("email", "profile", "verif", "security", "real-name", "identity", "实名", "邮箱", "认证")):
            act_url = "https://modelscope.cn/my/overview" if provider_id == "modelscope" else portal_url
            return {
                "category": "account_verification",
                "shortLabel": "需补全邮箱/实名认证",
                "isHardFailure": True,
                "backoffBaseSec": 7200,
                "backoffMaxSec": 86400,
                "actionUrl": act_url,
            }
        return {
            "category": "forbidden",
            "shortLabel": "权限受限或模型未开通",
            "isHardFailure": True,
            "backoffBaseSec": 3600,
            "backoffMaxSec": 86400,
            "actionUrl": portal_url,
        }
    if st == 429 or "429" in err_s or "rate limit" in low or (st == 422 and any(k in low for k in ("key limit exceeded", "daily limit", "limit exceeded", "quota"))):
        if any(k in low for k in ("free usage limit", "daily", "limit reached", "monthly", "key limit exceeded")):
            return {
                "category": "quota_limit_429",
                "shortLabel": "免费额度达周期上限(429)",
                "isHardFailure": False,
                "backoffBaseSec": 1800,
                "backoffMaxSec": 21600,
                "actionUrl": portal_url,
            }
        return {
            "category": "rate_limited",
            "shortLabel": "触发限流(429)",
            "isHardFailure": False,
            "backoffBaseSec": 600,
            "backoffMaxSec": 7200,
            "actionUrl": "",
        }
    if st in (400, 404, 410) or "404" in err_s or "410" in err_s or "not found" in low or "end of life" in low:
        return {
            "category": "model_unavailable",
            "shortLabel": "模型已下线或接入点未开通",
            "isHardFailure": True,
            "backoffBaseSec": 1800,
            "backoffMaxSec": 43200,
            "actionUrl": portal_url,
        }
    return {
        "category": "transient_network",
        "shortLabel": "上游超时或网络波动",
        "isHardFailure": False,
        "backoffBaseSec": 300,
        "backoffMaxSec": 3600,
        "actionUrl": "",
    }


def _compute_next_patrol_at(status_code: int, err_text: str, consecutive_failures: int, provider_id: str = "") -> float:
    diag = classify_probe_error(status_code, err_text, provider_id)
    exp = max(0, min(5, int(consecutive_failures or 1) - 1))
    delay = min(int(diag["backoffMaxSec"]), int(diag["backoffBaseSec"]) * (2 ** exp))
    return time.time() + delay


def _parse_iso_ts(val: str) -> float:
    s = str(val or "").strip()
    if not s:
        return 0.0
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def _auto_heal_account_model(
    account_id: str,
    *,
    failed_model: str = "",
    failed_status: int = 0,
) -> tuple[dict[str, Any] | None, str]:
    """Automatically probe fallback/live models when an account's model is deprecated (400/404/410)
    OR when a per-model free quota is exhausted (402 on Tencent TokenHub / DashScope / Volcengine Ark / OVH / OpenRouter).
    """
    acc = pool_store.get_account_secret(account_id)
    if not acc:
        return None, ""
    pid = acc["providerId"]
    is_per_model_quota = pid in pool_store.PER_MODEL_QUOTA_PROVIDERS
    bad_model = str(failed_model or acc.get("defaultModel") or "").strip()
    if bad_model and failed_status == 402 and is_per_model_quota:
        pool_store.mark_account_model_cooldown(account_id, bad_model, 24 * 3600, promote_next=False)
        acc = pool_store.get_account_secret(account_id) or acc

    cands = _discover_candidate_models(acc, exclude_models={bad_model} if bad_model else None)
    if not cands:
        return None, ""
    for cand in cands[:6]:
        ok, status, resp, err, latency = gateway_engine._call_upstream_chat(
            acc,
            cand,
            [{"role": "user", "content": "Reply OK"}],
            max_tokens=8,
            temperature=0.0,
            timeout=14,
        )
        if ok:
            with pool_store._LOCK:
                pool = pool_store.load_pool_raw()
                for a in pool["accounts"]:
                    if a["id"] == account_id:
                        a["defaultModel"] = cand
                        existing = [m for m in (a.get("models") or []) if m != cand]
                        merged_models = [cand] + [m for m in cands if m != cand] + existing
                        dedup: list[str] = []
                        for m in merged_models:
                            if m and m not in dedup:
                                dedup.append(m)
                        a["models"] = dedup[:16]
                        a["inPool"] = True
                        break
                pool_store.save_pool_raw(pool)
            pool_store.record_account_call_outcome(
                account_id,
                ok=True,
                status_code=status,
                latency_ms=latency,
                is_probe=True,
            )
            reply_txt, _, _, _ = gateway_engine._extract_reply_and_tokens(resp)
            return {
                "ok": True,
                "accountId": account_id,
                "providerId": pid,
                "model": cand,
                "httpStatus": status,
                "latencyMs": latency,
                "replyPreview": reply_txt[:120],
                "error": "",
                "autoHealed": True,
                "replacedModel": bad_model,
            }, cand
        if status == 402 and is_per_model_quota:
            # This single model's free package is spent; mark it 24h exhausted and keep trying sibling models!
            pool_store.mark_account_model_cooldown(account_id, cand, 24 * 3600, promote_next=False)
            continue
        # Stop early on account-wide auth / verification / billing errors
        if status in (401, 402, 403):
            break
    return None, ""


def check_account_balance_and_probe(account_id: str, *, also_probe_chat: bool = True) -> dict[str, Any]:
    """Query REAL provider balance API + run live chat ping (with auto model self-healing), updating persisted state."""
    acc = pool_store.get_account_secret(account_id)
    if not acc:
        return {"ok": False, "error": f"未找到账号：{account_id}"}
    pid = acc["providerId"]

    bal: dict[str, Any] | None = None
    if pid == "openrouter":
        bal = _check_openrouter_balance(acc)
    elif pid == "deepseek":
        bal = _check_deepseek_balance(acc)
    elif pid == "moonshot":
        bal = _check_moonshot_balance(acc)
    elif pid == "siliconflow":
        bal = _check_siliconflow_balance(acc)
    elif pid == "huggingface":
        bal = _check_hf_balance(acc)

    probe_res: dict[str, Any] | None = None
    healed_model = ""
    # Skip burning a chat ping if balance API already proved balance is 0 / unavailable
    if also_probe_chat and not (bal and bal.get("isFreeAvailable") is False and pid in ("deepseek", "moonshot")):
        probe_res = gateway_engine.probe_account(account_id)
        # Retry once cleanly on transient network/TLS EOF glitches (httpStatus == 0)
        if probe_res and not probe_res.get("ok") and int(probe_res.get("httpStatus") or 0) == 0:
            time.sleep(0.6)
            probe_res = gateway_engine.probe_account(account_id)
        # Auto-heal closed/deprecated models (400/404/410), stale Gemini, OR per-model 402 exhaustion!
        if probe_res and not probe_res.get("ok"):
            p_st = int(probe_res.get("httpStatus") or 0)
            preset = pool_store.PRESET_BY_ID.get(pid) or {}
            stale_gemini = pid == "gemini" and p_st == 0 and acc.get("defaultModel") not in (preset.get("freeModels") or [])
            per_model_402 = p_st == 402 and pid in pool_store.PER_MODEL_QUOTA_PROVIDERS
            if p_st in (400, 404, 410) or stale_gemini or per_model_402:
                if per_model_402:
                    healed_probe, healed_model = _auto_heal_account_model(
                        account_id,
                        failed_model=str(probe_res.get("model") or acc.get("defaultModel") or ""),
                        failed_status=p_st,
                    )
                else:
                    healed_probe, healed_model = _auto_heal_account_model(account_id)
                if healed_probe:
                    probe_res = healed_probe

    # Synthesize clear plain-Chinese balance info for providers without a dedicated balance endpoint
    if bal is None:
        preset = pool_store.PRESET_BY_ID.get(pid) or {}
        daily_lim = int(acc.get("dailyLimit") or preset.get("dailyLimit") or 500)
        used = int(acc.get("usedToday") or 0)
        rem = max(0, daily_lim - used)
        pct = max(0, min(100, int(round((rem / max(1, daily_lim)) * 100))))
        if probe_res and probe_res.get("ok"):
            if pid == "zhipu":
                hl = f"永久免费可用 · {probe_res['model']}"
                dtl = f"实测连通 {probe_res['latencyMs']}ms · 官方免费模型不扣余额 · 本机今日已调 {used} 次"
            elif pid == "modelscope":
                hl = f"今日约剩 {rem} / {daily_lim} 次免费"
                dtl = f"实测连通 {probe_res['latencyMs']}ms · 阿里魔搭官方每日 2,000 次免费推理"
            elif pid == "nvidia-nim":
                hl = f"85 个免费模型可用 · {probe_res['latencyMs']}ms"
                dtl = f"实测连通 {probe_res['model']} · 免绑卡 40 RPM · 本机今日已调 {used} 次"
            elif pid == "groq":
                hl = f"今日约剩 {rem} / {daily_lim} 次（LPU 极速）"
                dtl = f"实测连通 {probe_res['latencyMs']}ms · 30 RPM / 1,000 RPD 免费层"
            elif pid == "tencent-tokenhub":
                hl = f"免费体验可用 · {probe_res['model']}"
                dtl = f"实测连通 {probe_res['latencyMs']}ms · 腾讯云 TokenHub 免费额度（未开按量零扣费）· 今日已调 {used} 次"
            elif pid == "volcengine-ark":
                hl = f"免费 50万Tok/模型 · {probe_res['latencyMs']}ms"
                dtl = f"实测连通 {probe_res['model']} · 火山方舟国内直连 · 本机今日已调 {used} 次"
            elif pid == "dashscope":
                hl = f"免费 100万Tok/模型 · {probe_res['latencyMs']}ms"
                dtl = f"实测连通 {probe_res['model']} · 阿里云百炼国内直连 · 本机今日已调 {used} 次"
            elif pid == "gemini":
                hl = f"Google 免费层可用 · {probe_res['latencyMs']}ms"
                dtl = f"实测连通 {probe_res['model']} · 1M 上下文免绑卡 · 本机今日已调 {used} 次"
            elif pid == "siliconflow":
                hl = f"开源免费 + ¥16券可用 · {probe_res['latencyMs']}ms"
                dtl = f"实测连通 {probe_res['model']} · 国内直连开源免费模型 · 本机今日已调 {used} 次"
            else:
                hl = f"实测可用 · {probe_res['latencyMs']}ms"
                dtl = f"当前模型 {probe_res['model']} · 本机今日已调 {used}/{daily_lim} 次"
            bal = {
                "checked": True,
                "source": "真机探活",
                "headline": hl,
                "detail": dtl,
                "remaining": rem,
                "limit": daily_lim,
                "used": used,
                "unit": "次/天",
                "remainingPct": pct,
                "isFreeAvailable": True,
                "checkedAt": pool_store.iso_now(),
            }
        else:
            err_s = (probe_res or {}).get("error") or acc.get("lastError") or "暂未连通"
            p_st = int((probe_res or {}).get("httpStatus") or acc.get("lastErrorCode") or 0)
            diag = classify_probe_error(p_st, err_s, pid)
            bal = {
                "checked": True,
                "source": "真机探活",
                "headline": f"暂不可用 · {diag['shortLabel']}",
                "detail": err_s[:160],
                "errorCategory": diag["category"],
                "actionUrl": diag["actionUrl"],
                "remaining": 0,
                "limit": daily_lim,
                "used": used,
                "unit": "次/天",
                "remainingPct": 0,
                "isFreeAvailable": False,
                "checkedAt": pool_store.iso_now(),
            }
    else:
        # Merge live chat probe result into balanceInfo (e.g., HF 402 means free monthly inference credits exhausted)
        if probe_res and not probe_res.get("ok"):
            err_s = str(probe_res.get("error") or "")
            p_st = int(probe_res.get("httpStatus") or 0)
            diag = classify_probe_error(p_st, err_s, pid)
            if p_st == 402 or diag["category"] == "quota_exhausted":
                bal["headline"] = bal["headline"] + " · 免费推理额已耗尽"
                bal["detail"] = f"{acc.get('providerName') or pid} 免费推理额度已用完，已自动退避巡检并移出免费轮询"
                bal["errorCategory"] = diag["category"]
                bal["actionUrl"] = diag["actionUrl"]
                bal["remainingPct"] = 0
                bal["isFreeAvailable"] = False
            elif diag["isHardFailure"]:
                bal["errorCategory"] = diag["category"]
                bal["actionUrl"] = diag["actionUrl"]
                bal["isFreeAvailable"] = False
        elif probe_res and probe_res.get("ok"):
            bal["latencyMs"] = probe_res.get("latencyMs")
            bal["verifiedModel"] = probe_res.get("model")

    # Persist real balanceInfo, smart patrol backoff, & sync OpenRouter's exact dailyLimit/usedToday
    err_diag_for_alert: dict[str, Any] | None = None
    acc_alias = acc.get("alias") or acc.get("providerName") or account_id
    with pool_store._LOCK:
        pool = pool_store.load_pool_raw()
        for a in pool["accounts"]:
            if a["id"] == account_id:
                a["balanceInfo"] = bal
                if pid == "openrouter" and bal.get("limit"):
                    a["dailyLimit"] = int(bal["limit"])
                    a["usedToday"] = int(bal.get("used") or 0)
                if not bal.get("isFreeAvailable"):
                    p_st = int((probe_res or {}).get("httpStatus") or a.get("lastErrorCode") or 0)
                    err_s = str((probe_res or {}).get("error") or bal.get("detail") or a.get("lastError") or "")
                    diag = classify_probe_error(p_st, err_s, pid)
                    is_transient_net = probe_res is not None and p_st in (0, 429, 502, 503, 504)
                    if not is_transient_net:
                        a["inPool"] = False
                    if bal.get("headline") and a.get("lastStatus") == "untested":
                        a["lastStatus"] = "error"
                        a["lastError"] = bal.get("detail") or bal.get("headline")
                    consec = max(1, int(a.get("consecutiveFailures") or 1))
                    a["nextPatrolAt"] = _compute_next_patrol_at(p_st, err_s, consec, pid)
                    if diag["isHardFailure"]:
                        err_diag_for_alert = {"diag": diag, "err": err_s}
                else:
                    a["nextPatrolAt"] = 0.0
                    if probe_res and probe_res.get("ok"):
                        a["inPool"] = True
                break
        pool_store.save_pool_raw(pool)

    # Emit deduplicated local macOS / webhook alerts for actionable events
    if healed_model:
        alerts.emit_alert(
            f"model_healed:{account_id}:{healed_model}",
            level="info",
            title=f"{acc_alias} 模型已自动自愈",
            message=f"原模型失效，已自动切换为可用模型 {healed_model} 并恢复入池。",
            provider_id=pid,
            account_id=account_id,
            cooldown_sec=3600,
        )
    if err_diag_for_alert:
        d = err_diag_for_alert["diag"]
        alerts.emit_alert(
            f"channel_down:{account_id}:{d['category']}",
            level="error" if d["category"] in ("auth_invalid", "quota_exhausted") else "warn",
            title=f"{acc_alias} · {d['shortLabel']}",
            message=f"{(bal.get('detail') or err_diag_for_alert['err'])[:140]}（已开启指数退避巡检）",
            provider_id=pid,
            account_id=account_id,
            action_url=d.get("actionUrl") or "",
        )
    elif bal.get("isFreeAvailable"):
        for cat in ("auth_invalid", "quota_exhausted", "account_verification", "forbidden", "model_unavailable"):
            alerts.clear_alert_dedup(f"channel_down:{account_id}:{cat}")
        rem_pct = bal.get("remainingPct")
        lim_v = bal.get("limit")
        if isinstance(rem_pct, (int, float)) and isinstance(lim_v, (int, float)) and lim_v >= 20 and rem_pct <= 10:
            alerts.emit_alert(
                f"quota_low:{account_id}",
                level="warn",
                title=f"{acc_alias} 免费额度即将耗尽",
                message=f"当前剩余仅 {int(rem_pct)}%（{bal.get('headline') or ''}），建议及时补充通道。",
                provider_id=pid,
                account_id=account_id,
                action_url=pool_store.get_provider_billing(pid).get("rechargeUrl") or "",
                cooldown_sec=6 * 3600,
            )

    return {
        "ok": True,
        "accountId": account_id,
        "balanceInfo": bal,
        "probe": probe_res,
        "healedModel": healed_model,
    }


def _check_budget_alerts() -> None:
    budget = pool_store.get_budget_status()
    if not budget.get("paidFallbackEnabled"):
        return
    cap = float(budget.get("dailyBudgetCny") or 5.0)
    spent = float(budget.get("spentCnyToday") or 0.0)
    if cap <= 0:
        return
    ratio = spent / cap
    if not budget.get("withinGuard") or ratio >= 1.0:
        alerts.emit_alert(
            f"budget_cap:{budget['day']}",
            level="error",
            title="今日付费兜底预算已触顶",
            message=f"今日估算已花 ¥{spent:.3f} / 上限 ¥{cap:.2f}（{budget.get('paidCallsToday')} 次），已自动熔断保护。",
            cooldown_sec=12 * 3600,
        )
    elif ratio >= 0.8:
        alerts.emit_alert(
            f"budget_warn:{budget['day']}",
            level="warn",
            title="今日付费兜底预算已达 80%",
            message=f"今日估算已花 ¥{spent:.3f} / 上限 ¥{cap:.2f}，到达上限后将自动停止付费兜底。",
            cooldown_sec=6 * 3600,
        )


def run_auto_sync_cycle(*, include_healthy: bool = True, scheduled: bool = False) -> dict[str, Any]:
    """Zero-touch smart maintenance cycle:
    1) Auto-import any newly present local free-tier keys (.env / runtime-server/.env / keys.json)
    2) When scheduled=True:
       - Refresh healthy channels whose balanceInfo is older than `healthyRefreshMinutes`
         (for real-balance-API channels, refresh balance API without wasting chat tokens)
       - Re-probe unhealthy/out-of-pool channels ONLY when their exponential backoff (`nextPatrolAt`) is due
    3) Auto-heal closed/deprecated models (400/404), promote recovered channels, and emit deduplicated alerts
    """
    imp = pool_store.auto_import_local_keys(initial_boot=False)
    accs = pool_store.list_accounts_ui()
    settings = pool_store.load_settings()
    now_ts = time.time()
    healthy_refresh_sec = int(settings.get("healthyRefreshMinutes") or 90) * 60
    balance_api_pids = {"openrouter", "deepseek", "moonshot"}

    # List of (account_id, also_probe_chat)
    targets: list[tuple[str, bool]] = []
    skipped_backoff = 0
    for a in accs:
        if not a.get("enabled"):
            continue
        is_healthy_in_pool = a.get("effectiveStatus") == "healthy" and bool(a.get("inPool"))
        if include_healthy and not scheduled:
            targets.append((a["id"], True))
            continue

        if scheduled:
            if is_healthy_in_pool:
                checked_ts = _parse_iso_ts((a.get("balanceInfo") or {}).get("checkedAt") or "")
                max_age = min(healthy_refresh_sec, 3600) if a.get("providerId") in balance_api_pids else healthy_refresh_sec
                if checked_ts <= 0 or (now_ts - checked_ts) >= max_age:
                    # Balance-API providers don't need to burn chat tokens when already healthy
                    need_chat = a.get("providerId") not in balance_api_pids
                    targets.append((a["id"], need_chat))
            else:
                next_at = float(a.get("nextPatrolAt") or 0.0)
                if next_at > now_ts:
                    skipped_backoff += 1
                    continue
                targets.append((a["id"], True))
        else:
            if not is_healthy_in_pool:
                targets.append((a["id"], True))

    results = []
    if targets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(targets)))) as ex:
            futs = [ex.submit(check_account_balance_and_probe, aid, also_probe_chat=probe_chat) for aid, probe_chat in targets]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as exc:
                    results.append({"ok": False, "error": str(exc)[:160]})
    _check_budget_alerts()
    healed = [
        {"accountId": r.get("accountId"), "model": r.get("healedModel")}
        for r in results
        if r.get("healedModel")
    ]
    ok_avail = sum(1 for r in results if (r.get("balanceInfo") or {}).get("isFreeAvailable"))
    return {
        "ok": True,
        "scheduled": scheduled,
        "imported": imp.get("imported") or [],
        "importedCount": int(imp.get("importedCount") or 0),
        "healedModels": healed,
        "checked": len(results),
        "skippedBackoff": skipped_backoff,
        "available": ok_avail,
        "accounts": pool_store.list_accounts_ui(),
        "summary": pool_store.compute_pool_summary(),
        "billing": build_billing_overview(),
        "agentManifest": build_agent_manifest(),
        "alerts": alerts.list_alerts(limit=15, unread_only=True),
    }


def refresh_all_balances() -> dict[str, Any]:
    accs = pool_store.list_accounts_ui()
    ids = [a["id"] for a in accs if a.get("enabled")]
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(ids)))) as ex:
        futs = [ex.submit(check_account_balance_and_probe, aid, also_probe_chat=True) for aid in ids]
        for fut in concurrent.futures.as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as exc:
                results.append({"ok": False, "error": str(exc)[:160]})
    ok_avail = sum(1 for r in results if (r.get("balanceInfo") or {}).get("isFreeAvailable"))
    return {
        "ok": True,
        "checked": len(results),
        "available": ok_avail,
        "results": results,
        "accounts": pool_store.list_accounts_ui(),
        "summary": pool_store.compute_pool_summary(),
    }


def quick_authorize(payload: dict[str, Any]) -> dict[str, Any]:
    """One-step beginner authorization: paste 1 or multiple keys -> auto-detect provider -> save -> check real balance & probe."""
    raw_keys = str(payload.get("apiKey") or payload.get("keys") or "").strip()
    hint_provider = str(payload.get("providerId") or "").strip()
    if not raw_keys:
        return {"ok": False, "error": "请先粘贴 API Key"}

    lines = [l.strip() for l in raw_keys.splitlines() if l.strip() and not l.strip().startswith("#")]
    created_ids: list[str] = []
    results: list[dict[str, Any]] = []

    for idx, line in enumerate(lines, 1):
        alias_override = ""
        key_val = line
        if "|" in line:
            alias_override, key_val = [x.strip() for x in line.split("|", 1)]
        pid = hint_provider or detect_provider_from_key(key_val) or ""
        if not pid:
            results.append({"ok": False, "maskedKey": pool_store.mask_secret(key_val), "error": "无法自动识别厂商，请点对应平台卡片里的「粘 Key 授权」"})
            continue
        preset = pool_store.PRESET_BY_ID.get(pid) or pool_store.PRESET_BY_ID["custom"]
        acct_patch: dict[str, Any] = {
            "providerId": pid,
            "alias": alias_override or f"{preset['name']} · 免费号",
            "apiKey": key_val,
            "inPool": True,
            "enabled": True,
            "priority": 90,
        }
        if pid == "cloudflare-workers-ai" and "{ACCOUNT_ID}" in str(preset.get("baseUrl") or ""):
            cf_acct = ""
            env_sec = pool_store.read_local_env_secrets()
            for ek in ("CLOUDFLARE_ACCOUNT_ID", "CF_ACCOUNT_ID", "R2_ACCOUNT_ID"):
                v = str(env_sec.get(ek) or "").strip()
                if re.fullmatch(r"[0-9a-fA-F]{32}", v):
                    cf_acct = v
                    break
            if cf_acct:
                acct_patch["baseUrl"] = str(preset["baseUrl"]).replace("{ACCOUNT_ID}", cf_acct)
        up = pool_store.upsert_account(acct_patch)
        if not up.get("ok"):
            results.append({"ok": False, "providerId": pid, "error": up.get("error")})
            continue
        aid = up["account"]["id"]
        created_ids.append(aid)
        chk = check_account_balance_and_probe(aid, also_probe_chat=True)
        bal = chk.get("balanceInfo") or {}
        results.append(
            {
                "ok": bool(bal.get("isFreeAvailable")),
                "accountId": aid,
                "providerId": pid,
                "providerName": preset["name"],
                "balanceHeadline": bal.get("headline") or "",
                "detail": bal.get("detail") or "",
                "latencyMs": (chk.get("probe") or {}).get("latencyMs") or 0,
            }
        )

    ok_cnt = sum(1 for r in results if r.get("ok"))
    return {
        "ok": len(created_ids) > 0,
        "authorizedCount": len(created_ids),
        "liveAvailableCount": ok_cnt,
        "results": results,
        "accounts": pool_store.list_accounts_ui(),
        "summary": pool_store.compute_pool_summary(),
    }


def build_billing_overview() -> dict[str, Any]:
    """Return every provider's official recharge portal, supported payment methods, live balance, and budget guard."""
    accs = pool_store.list_accounts_ui()
    by_pid: dict[str, list[dict[str, Any]]] = {}
    for a in accs:
        by_pid.setdefault(a["providerId"], []).append(a)

    order = [
        "tencent-tokenhub", "siliconflow", "deepseek", "openrouter", "zhipu", "dashscope",
        "volcengine-ark", "moonshot", "modelscope", "groq", "gemini",
        "mistral", "cerebras", "nvidia-nim", "huggingface",
    ]
    providers: list[dict[str, Any]] = []
    for pid in order:
        preset = pool_store.PRESET_BY_ID.get(pid)
        if not preset:
            continue
        b = pool_store.get_provider_billing(pid)
        linked = by_pid.get(pid) or []
        best = linked[0] if linked else None
        for cand in linked:
            if cand.get("enabled") and ((cand.get("balanceInfo") or {}).get("hasPaidBalance") or cand.get("effectiveStatus") == "healthy"):
                best = cand
                break
        bal = (best.get("balanceInfo") or {}) if best else {}
        providers.append({
            "providerId": pid,
            "name": preset["name"],
            "regionLabel": preset.get("regionLabel") or "",
            "cnDirect": bool(preset.get("cnDirect")),
            "tierBadge": preset.get("tierBadge") or "",
            "portalUrl": preset.get("portalUrl") or "",
            "rechargeUrl": b.get("rechargeUrl") or preset.get("portalUrl") or "",
            "billingUrl": b.get("billingUrl") or b.get("rechargeUrl") or "",
            "methods": b.get("methods") or [],
            "cnPay": bool(b.get("cnPay")),
            "supportsBalanceApi": bool(b.get("supportsBalanceApi")),
            "supportsPaidFallback": bool(b.get("supportsPaidFallback")),
            "minTopup": b.get("minTopup") or "",
            "currency": b.get("currency") or "CNY",
            "estCnyPer1MTokens": float(b.get("estCnyPer1MTokens") or 0.0),
            "paidModel": b.get("paidModel") or "",
            "priceNote": b.get("priceNote") or "",
            "connected": bool(best),
            "accountId": best["id"] if best else "",
            "paidFallbackAllowed": bool(best.get("paidFallbackAllowed")) if best else False,
            "balanceHeadline": bal.get("headline") or ("已接入" if best else "未接入"),
            "paidBalance": bal.get("paidBalance"),
            "paidCurrency": bal.get("paidCurrency") or b.get("currency") or "CNY",
            "hasPaidBalance": bool(bal.get("hasPaidBalance")),
        })

    return {
        "ok": True,
        "budget": pool_store.get_budget_status(),
        "providers": providers,
        "updatedAt": pool_store.iso_now(),
    }


def build_agent_manifest() -> dict[str, Any]:
    """Structured machine-readable manifest specifically designed for AI Agents."""
    accs = pool_store.list_accounts_ui()
    settings = pool_store.load_settings()
    budget = pool_store.get_budget_status()
    available = []
    unavailable = []
    for a in accs:
        bal = a.get("balanceInfo") or {}
        is_avail = bool(a.get("enabled") and (a.get("effectiveStatus") == "healthy" or bal.get("isFreeAvailable")))
        rec = {
            "accountId": a["id"],
            "alias": a["alias"],
            "providerId": a["providerId"],
            "providerName": a["providerName"],
            "cnDirect": bool(a.get("cnDirect")),
            "inAutoPool": bool(a.get("enabled") and a.get("inPool")),
            "paidFallbackAllowed": bool(a.get("paidFallbackAllowed")),
            "paidBalance": bal.get("paidBalance"),
            "paidCurrency": bal.get("paidCurrency"),
            "defaultModel": a["defaultModel"],
            "paidModel": a.get("paidModel") or a["defaultModel"],
            "models": a.get("models") or [],
            "balanceHeadline": bal.get("headline") or f"今日剩 {a.get('remainingToday')}/{a.get('dailyLimit')} 次",
            "balanceDetail": bal.get("detail") or a.get("note") or "",
            "latencyMs": a.get("lastLatencyMs") or 0,
            "status": a.get("effectiveStatus"),
        }
        if is_avail:
            available.append(rec)
        else:
            rec["reason"] = a.get("lastError") or bal.get("detail") or "未测活或余额不足"
            unavailable.append(rec)

    gateway_url = "http://127.0.0.1:8789/v1"
    api_key = settings.get("gatewayApiKey") or "sk-tokenspring-local"
    if api_key == "sk-free-cockpit-local":
        api_key = "sk-tokenspring-local"
    avail_lines = "\n".join(
        f"- {x['alias']} (`{x['defaultModel']}`): {x['balanceHeadline']} ({x['latencyMs']}ms)"
        for x in available
    ) or "- 暂无已授权的可用免费通道，请先在 http://127.0.0.1:8789/ 粘贴免费 API Key"

    smart_note = (
        f"已开启（每日上限 ¥{budget['dailyBudgetCny']:g}，今日已估 ¥{budget['spentCnyToday']:.3f}）"
        if budget["paidFallbackEnabled"]
        else f"默认关闭（可在工作台开启；每日上限 ¥{budget['dailyBudgetCny']:g}）"
    )
    copy_prompt = (
        "你可以直接调用我本机的「算力泉 TokenSpring」大模型聚流池，免费优先且自动轮询切号：\n"
        f"- Base URL (OpenAI 兼容): {gateway_url}\n"
        "- Anthropic 兼容端点: http://127.0.0.1:8789/v1/messages\n"
        "- MCP 接入: HTTP JSON-RPC POST http://127.0.0.1:8789/mcp | 工具清单 GET http://127.0.0.1:8789/api/mcp/tools | Stdio: python3 mcp_server.py\n"
        f"- API Key: {api_key} (本机免密直连)\n"
        "- 纯免费路由 Model: auto:free（默认 A 级及以上；高要求 S 级旗舰用 auto:strong；国内直连用 auto:cn-free；精确指定用 provider::model）\n"
        "- Agent 强工具调用路由 Model: auto:agent（高上下文 + 强 Function Calling，剔除小模型；claude-*/gpt-5* 自动映射）\n"
        f"- 免费优先+低价付费兜底 Model: auto:smart（{smart_note}）\n"
        "- 免费模型全景清单: GET http://127.0.0.1:8789/api/models/catalog (?format=json|md) | 页面 http://127.0.0.1:8789/#models\n"
        "- 批量并发接口: POST http://127.0.0.1:8789/api/batch/start\n"
        "- 实时可用额度清单: GET http://127.0.0.1:8789/llms.txt\n"
        "- 在线展示站: https://tokenspring.wodeapp.cn\n"
        "- 开源 GitHub: https://github.com/diankourenxia/tokenspring\n"
        "当前已实测可用的通道：\n"
        f"{avail_lines}"
    )

    mcp_script_path = str((Path(__file__).resolve().parent / "mcp_server.py"))
    return {
        "ok": True,
        "service": "TokenSpring · 算力泉",
        "updatedAt": pool_store.iso_now(),
        "gitRepo": "https://github.com/diankourenxia/tokenspring",
        "publicShowcaseUrl": "https://tokenspring.wodeapp.cn",
        "gatewayBaseUrl": gateway_url,
        "chatEndpoint": f"{gateway_url}/chat/completions",
        "anthropicMessagesEndpoint": "http://127.0.0.1:8789/v1/messages",
        "modelsEndpoint": f"{gateway_url}/models",
        "modelCatalogEndpoint": "http://127.0.0.1:8789/api/models/catalog",
        "modelCatalogMarkdownEndpoint": "http://127.0.0.1:8789/api/models/catalog?format=md",
        "modelShowcaseUi": "http://127.0.0.1:8789/#models",
        "qualityAuditEndpoint": "http://127.0.0.1:8789/api/quality/audit",
        "discoveryStatusEndpoint": "http://127.0.0.1:8789/api/discovery/status",
        "mcpHttpEndpoint": "http://127.0.0.1:8789/mcp",
        "mcpToolsEndpoint": "http://127.0.0.1:8789/api/mcp/tools",
        "mcp": {
            "serverName": "tokenspring-mcp",
            "httpEndpoint": "http://127.0.0.1:8789/mcp",
            "toolsEndpoint": "http://127.0.0.1:8789/api/mcp/tools",
            "stdioCommand": ["python3", mcp_script_path],
            "cursorConfigSnippet": {
                "mcpServers": {
                    "tokenspring": {
                        "command": "python3",
                        "args": [mcp_script_path],
                    }
                }
            },
        },
        "batchStartEndpoint": "http://127.0.0.1:8789/api/batch/start",
        "arenaEndpoint": "http://127.0.0.1:8789/api/arena/run",
        "alertsEndpoint": "http://127.0.0.1:8789/api/alerts",
        "dailyReviewEndpoint": "http://127.0.0.1:8789/api/review/daily",
        "reviewsEndpoint": "http://127.0.0.1:8789/api/reviews",
        "schedulerEndpoint": "http://127.0.0.1:8789/api/scheduler/status",
        "llmsTxtUrl": "http://127.0.0.1:8789/llms.txt",
        "cliCommand": "tokenspring",
        "sharedSdks": {
            "node": str((Path(__file__).resolve().parent / "sdk" / "tokenspring.mjs")),
            "python": str((Path(__file__).resolve().parent / "sdk" / "tokenspring.py")),
        },
        "supportsStreaming": True,
        "supportsTools": True,
        "apiKey": api_key,
        "requireAuth": bool(settings.get("requireAuth")),
        "recommendedModel": "auto:free",
        "virtualModels": gateway_engine.VIRTUAL_MODELS,
        "budget": budget,
        "availableCount": len(available),
        "availableChannels": available,
        "unavailableChannels": unavailable,
        "copyPromptForAi": copy_prompt,
    }


def render_llms_txt() -> str:
    m = build_agent_manifest()
    lines = [
        "# TokenSpring (算力泉) — Local Free LLM Pool for AI Agents",
        "",
        f"Updated: {m['updatedAt']}",
        f"GitHub Repository: {m['gitRepo']}",
        f"Public Showcase Site: {m['publicShowcaseUrl']}",
        f"OpenAI-Compatible Base URL: {m['gatewayBaseUrl']} (true SSE streaming + tools/response_format supported)",
        f"Anthropic-Compatible Endpoint: {m['anthropicMessagesEndpoint']} (Claude Code ready: ANTHROPIC_BASE_URL=http://127.0.0.1:8789)",
        f"MCP Endpoint (HTTP JSON-RPC 2.0): POST {m['mcpHttpEndpoint']} | Tools: GET {m['mcpToolsEndpoint']}",
        f"MCP Server (Stdio): python3 {m['mcp']['stdioCommand'][1]}",
        f"Free Model Showcase & Catalog: {m['modelShowcaseUi']} | JSON: GET {m['modelCatalogEndpoint']} | Markdown: GET {m['modelCatalogMarkdownEndpoint']}",
        f"Quality Audit & Discovery: GET {m['qualityAuditEndpoint']} | GET {m['discoveryStatusEndpoint']}",
        f"API Key: {m['apiKey']} (auth required: {m['requireAuth']})",
        "Recommended Model: auto:free (S/A quality gated round-robin across all healthy free channels with 429 failover)",
        "Flagship Only Model: auto:strong (strictly S-tier flagship free models; exact targeting via provider::model)",
        "Agent / Multi-Tool Model: auto:agent (strong tool-calling + large-context free channels only; claude-*/gpt-5*/o3* auto-alias here)",
        "Domestic Low-Latency Model: auto:cn-free",
        f"Scheduler & Congestion Control: GET {m['schedulerEndpoint']} (send header X-TokenSpring-Priority: high|normal|low)",
        f"Daily Utilization Review: GET {m['dailyReviewEndpoint']} (?format=json|md&date=YYYY-MM-DD&save=0|1) | GET {m['reviewsEndpoint']}",
        "Global CLI: tokenspring status | ask | batch | review | models | llms",
        "Zero-Dep SDKs: sdk/tokenspring.mjs (Node ESM) & sdk/tokenspring.py (Python stdlib)",
        "",
        f"## Currently Available Free Channels ({m['availableCount']})",
    ]
    if m["availableChannels"]:
        for c in m["availableChannels"]:
            lines.append(
                f"- {c['alias']} [{c['providerId']}] | model=`{c['defaultModel']}` | "
                f"quota={c['balanceHeadline']} | latency={c['latencyMs']}ms | cnDirect={c['cnDirect']}"
            )
            if len(c["models"]) > 1:
                lines.append(f"  extra models: {', '.join(c['models'][:6])}")
    else:
        lines.append("- None authorized yet. Open http://127.0.0.1:8789/ to paste a free API key.")

    if m["unavailableChannels"]:
        lines.append("")
        lines.append("## Currently Unavailable / Empty Channels (auto-skipped by auto:free)")
        for c in m["unavailableChannels"]:
            lines.append(f"- {c['alias']} [{c['providerId']}]: {c['balanceHeadline']} ({c['reason'][:90]})")

    lines.extend(
        [
            "",
            "## Quick Single Call (curl)",
            "```bash",
            f"curl -s {m['chatEndpoint']} \\",
            '  -H "Content-Type: application/json" \\',
            '  -d \'{"model":"auto:free","messages":[{"role":"user","content":"Hello"}]}\'',
            "```",
            "",
            "## Quick Batch Call (POST /api/batch/start)",
            "```json",
            json.dumps(
                {
                    "name": "ai-batch",
                    "routeModel": "auto:free",
                    "promptTemplate": "Summarize in 15 words: {{input}}",
                    "inputs": ["item 1", "item 2", "item 3"],
                    "concurrency": 3,
                },
                ensure_ascii=False,
                indent=2,
            ),
            "```",
        ]
    )
    return "\n".join(lines) + "\n"

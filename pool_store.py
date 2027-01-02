#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Multi-Provider & Multi-Key Account Pool Store
====================================================================
Manages free AI model API accounts/keys (supports multiple keys per provider),
per-key daily RPD/RPM usage counters, 429 cooldown windows, health status,
tags/notes, batch operations, and safe one-click auto-import from local
.env files or TOKENSPRING_ENV_FILES / TOKENSPRING_KEYS_JSON (API never returns plaintext keys).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import model_quality

PROJECT_DIR = Path(__file__).resolve().parent
_DEFAULT_DATA_DIR = (
    Path.home() / ".tokenspring" / "data"
    if "site-packages" in str(PROJECT_DIR)
    else (PROJECT_DIR / "data")
)
DATA_DIR = Path(os.environ.get("TOKENSPRING_DATA_DIR") or _DEFAULT_DATA_DIR).expanduser()
CUSTOM_PROVIDERS_DIR = PROJECT_DIR / "providers" / "custom.d"
POOL_PATH = DATA_DIR / "pool.json"
SETTINGS_PATH = DATA_DIR / "settings.json"
LOGS_PATH = DATA_DIR / "request-logs.jsonl"
BATCH_DIR = DATA_DIR / "batch-jobs"

KEYS_PATH = Path(os.environ["TOKENSPRING_KEYS_JSON"]).expanduser() if os.environ.get("TOKENSPRING_KEYS_JSON") else None

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))
_LOCK = threading.RLock()
_POOL_CACHE: tuple[tuple[str, int, int, str], str] | None = None
_SETTINGS_CACHE: tuple[tuple[str, int, int], str] | None = None


def clear_caches() -> None:
    """Clear in-memory mtime caches (useful for tests or external file swaps)."""
    global _POOL_CACHE, _SETTINGS_CACHE
    with _LOCK:
        _POOL_CACHE = None
        _SETTINGS_CACHE = None

# Built-in provider catalog (OpenAI-compatible free model endpoints + official claim portals)
PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "providerId": "openrouter",
        "name": "OpenRouter",
        "region": "agg",
        "regionLabel": "聚合网关",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "FREE",
        "planStyle": "pro",
        "baseUrl": "https://openrouter.ai/api/v1",
        "portalUrl": "https://openrouter.ai/settings/keys",
        "defaultModel": "nvidia/nemotron-3.5-lightning:free",
        "freeModels": [
            "nvidia/nemotron-3.5-lightning:free",
            "recursive/flint-v1.1:free",
            "openrouter/free",
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "z-ai/glm-5.3:free",
            "prime-intellect/intellect-4:free",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "nvidia/nemotron-3.5-super-vl:free",
        ],
        "dailyLimit": 50,
        "rpmLimit": 20,
        "quotaNote": ":free 模型 20 RPM / 50 RPD（充 $10 提至 1,000 RPD）",
        "localEnvKeys": ["OPENROUTER_API_KEY"],
        "extraHeaders": {"HTTP-Referer": "http://127.0.0.1:8789", "X-Title": "TokenSpring"},
        "capabilities": ["chat", "vision", "coding", "tools", "agent"],
    },
    {
        "providerId": "gemini",
        "name": "Google AI Studio",
        "region": "global",
        "regionLabel": "海外官方",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "FREE",
        "planStyle": "ultra",
        "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai",
        "portalUrl": "https://aistudio.google.com/apikey",
        "defaultModel": "gemini-3.5-flash-lite",
        "freeModels": [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-3.6-flash",
            "gemma-4-31b-it",
            "gemma-4-26b-a4b-it",
            "gemini-4-hydrogen",
            "gemini-flash-lite-latest",
            "gemini-flash-latest",
        ],
        "dailyLimit": 1000,
        "rpmLimit": 15,
        "quotaNote": "Gemini Flash / Flash-Lite 官方免费层，1M 超长上下文，免绑卡",
        "localEnvKeys": ["GEMINI_FREE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "vision", "coding", "tools", "agent"],
    },
    {
        "providerId": "modelscope",
        "name": "阿里魔搭 ModelScope",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "tierBadge": "2000/天",
        "planStyle": "plus",
        "baseUrl": "https://api-inference.modelscope.cn/v1",
        "portalUrl": "https://modelscope.cn/my/settings/token",
        "defaultModel": "Qwen/Qwen3.8-Flash-Next",
        "freeModels": [
            "Qwen/Qwen3.8-Flash-Next",
            "Qwen/Qwen4-35B-A3B",
            "deepseek-ai/DeepSeek-V4.1-Flash-1214",
            "ZhipuAI/GLM-4.7-Flash",
        ],
        "dailyLimit": 2000,
        "rpmLimit": 30,
        "quotaNote": "国内直连，全账号每日 2,000 次免费 API 推理（单模型约 200–500 次/天，单模型限流自动隔离并轮转同号其余模型）",
        "localEnvKeys": ["MODELSCOPE_API_KEY", "MODELSCOPE_TOKEN"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "nvidia-nim",
        "name": "NVIDIA NIM",
        "region": "global",
        "regionLabel": "海外官方",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "85模型",
        "planStyle": "individual",
        "baseUrl": "https://integrate.api.nvidia.com/v1",
        "portalUrl": "https://build.nvidia.com/settings/api-keys",
        "defaultModel": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "freeModels": [
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "qwen/qwen4-35b-a3b",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "z-ai/glm-5.3-flash",
            "moonshotai/kimi-k3.1-pro",
            "minimaxai/minimax-m3.1-flash",
        ],
        "dailyLimit": 1000,
        "rpmLimit": 40,
        "quotaNote": "85+ 开源模型免费托管，免绑卡，最高 40 RPM",
        "localEnvKeys": ["NVIDIA_API_KEY", "NVIDIA_NIM_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "groq",
        "name": "GroqCloud",
        "region": "global",
        "regionLabel": "海外极速",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "LPU极速",
        "planStyle": "business",
        "baseUrl": "https://api.groq.com/openai/v1",
        "portalUrl": "https://console.groq.com/keys",
        "defaultModel": "qwen/qwen3.8-27b",
        "freeModels": [
            "qwen/qwen3.8-27b",
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "llama-3.3-70b-versatile",
        ],
        "dailyLimit": 1000,
        "rpmLimit": 30,
        "quotaNote": "LPU 极速推理免费层：30 RPM / 1,000 RPD，免绑卡",
        "localEnvKeys": ["GROQ_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "zhipu",
        "name": "智谱 BigModel",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "tierBadge": "永久免费",
        "planStyle": "plus",
        "baseUrl": "https://open.bigmodel.cn/api/paas/v4",
        "portalUrl": "https://bigmodel.cn/usercenter/proj-mgmt/apikeys",
        "defaultModel": "glm-5.3-flash",
        "freeModels": [
            "glm-5.3-flash",
            "glm-4.5-flash",
            "glm-4-flash",
            "glm-4.7-flash",
            "glm-4v-flash",
            "cogvideox-flash",
        ],
        "dailyLimit": 5000,
        "rpmLimit": 60,
        "quotaNote": "GLM-4-Flash / 4.5-Flash / CogVideoX-Flash 官方永久免费模型",
        "localEnvKeys": ["ZAI_API_KEY", "ZHIPU_API_KEY", "BIGMODEL_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "vision", "video", "tools"],
    },
    {
        "providerId": "siliconflow",
        "name": "硅基流动 SiliconFlow",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "tierBadge": "永久免费",
        "planStyle": "plus",
        "baseUrl": "https://api.siliconflow.cn/v1",
        "portalUrl": "https://cloud.siliconflow.cn/account/ak",
        "defaultModel": "THUDM/GLM-4-9B-0414",
        "freeModels": [
            "THUDM/GLM-4-9B-0414",
            "Qwen/Qwen3-8B",
            "THUDM/GLM-Z1-9B-0414",
            "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B",
            "Qwen/Qwen2.5-7B-Instruct",
        ],
        "dailyLimit": 3000,
        "rpmLimit": 60,
        "quotaNote": "国内直连，开源小尺寸模型永久免费 + 新人注册送赠金",
        "localEnvKeys": ["SILICONFLOW_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding"],
    },
    {
        "providerId": "dashscope",
        "name": "阿里云百炼 DashScope",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "tierBadge": "100万Tok",
        "planStyle": "trial",
        "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "portalUrl": "https://bailian.console.aliyun.com/?apiKey=1",
        "defaultModel": "deepseek-v4.1-flash-1214",
        "freeModels": [
            "deepseek-v4.1-flash-1214",
            "qwen4-35b-a3b",
            "glm-5.4",
            "qwen-plus",
            "qwen-turbo",
        ],
        "dailyLimit": 2000,
        "rpmLimit": 60,
        "quotaNote": "新开通模型普遍赠 100 万免费 Token（90–180 天有效），含 HappyHorse 视频试用",
        "localEnvKeys": ["DASHSCOPE_API_KEY", "QWEN_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "vision", "coding", "tools", "agent"],
    },
    {
        "providerId": "volcengine-ark",
        "name": "火山方舟 Volcengine Ark",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "tierBadge": "50万/模型",
        "planStyle": "trial",
        "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
        "portalUrl": "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
        "defaultModel": "deepseek-v4-1-flash-economy-261214",
        "freeModels": [
            "deepseek-v4-1-flash-economy-261214",
            "coze-2-2-turbo-261215",
            "deepseek-v4-1-flash-261214",
            "doubao-seed-2-2-turbo-261215",
            "glm-5-4-261123",
        ],
        "dailyLimit": 2000,
        "rpmLimit": 60,
        "quotaNote": "每个主力模型默认送 50 万免费 Token，国内低延迟直连",
        "localEnvKeys": ["ARK_API_KEY", "VOLC_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "vision", "coding", "tools", "agent"],
    },
    {
        "providerId": "tencent-tokenhub",
        "name": "腾讯云 TokenHub",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "tierBadge": "免费体验",
        "planStyle": "plus",
        "baseUrl": "https://tokenhub.tencentmaas.com/v1",
        "portalUrl": "https://console.cloud.tencent.com/tokenhub/open-management",
        "defaultModel": "deepseek/deepseek-flash",
        "freeModels": [
            "deepseek/deepseek-flash",
            "hy4-flash",
            "glm-5.3-flashx",
            "glm-5.3-flash",
            "deepseek-v4-pro-0813",
            "kimi-k3.1-pro",
        ],
        "dailyLimit": 5000,
        "rpmLimit": 300,
        "quotaNote": "腾讯云 TokenHub 免费体验池（未开通按量绝对零扣费 · 600 RPM · 70+ 模型可领免费额度）",
        "localEnvKeys": ["TOKENHUB_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "cerebras",
        "name": "Cerebras Inference",
        "region": "global",
        "regionLabel": "海外极速",
        "cnDirect": False,
        "noCard": False,
        "freeTier": False,
        "tierBadge": "需绑卡激活",
        "planStyle": "paid",
        "baseUrl": "https://api.cerebras.ai/v1",
        "portalUrl": "https://cloud.cerebras.ai/",
        "defaultModel": "llama-3.3-70b",
        "freeModels": ["llama-3.3-70b", "qwen-3-32b", "llama3.1-8b"],
        "dailyLimit": 1000,
        "rpmLimit": 30,
        "quotaNote": "新号需先绑定付款方式才能激活 API 并领取 $5 试用额度（非免卡免费渠道）",
        "localEnvKeys": ["CEREBRAS_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "mistral",
        "name": "Mistral Studio",
        "region": "global",
        "regionLabel": "海外官方",
        "cnDirect": False,
        "noCard": False,
        "freeTier": False,
        "tierBadge": "API需付费",
        "planStyle": "paid",
        "baseUrl": "https://api.mistral.ai/v1",
        "portalUrl": "https://console.mistral.ai/api-keys",
        "defaultModel": "mistral-small-latest",
        "freeModels": ["mistral-small-latest", "codestral-latest", "open-mistral-nemo"],
        "dailyLimit": 500,
        "rpmLimit": 10,
        "quotaNote": "官方 Free 计划现仅含 Vibe 额度，调用 API 需开启 pay-as-you-go 付费（已严格隔离出 auto:free）",
        "localEnvKeys": ["MISTRAL_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "huggingface",
        "name": "HuggingFace Inference",
        "region": "global",
        "regionLabel": "海外开源",
        "cnDirect": False,
        "noCard": False,
        "freeTier": False,
        "tierBadge": "付费/PRO",
        "planStyle": "paid",
        "baseUrl": "https://router.huggingface.co/v1",
        "portalUrl": "https://huggingface.co/settings/tokens",
        "defaultModel": "Qwen/Qwen2.5-72B-Instruct",
        "freeModels": [
            "Qwen/Qwen2.5-72B-Instruct",
            "meta-llama/Llama-3.3-70B-Instruct",
            "deepseek-ai/DeepSeek-R1",
        ],
        "dailyLimit": 300,
        "rpmLimit": 15,
        "quotaNote": "HF Inference Router 现需付费额度或 PRO 订阅（已隔离出 auto:free）",
        "localEnvKeys": ["HUGGINGFACE_API_KEY", "HF_TOKEN"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding"],
    },
    {
        "providerId": "cloudflare-workers-ai",
        "name": "Cloudflare Workers AI",
        "region": "global",
        "regionLabel": "边缘算力",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "10K/天",
        "planStyle": "individual",
        "baseUrl": "https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
        "portalUrl": "https://dash.cloudflare.com/profile/api-tokens",
        "defaultModel": "@cf/openai/gpt-oss-120b",
        "freeModels": [
            "@cf/openai/gpt-oss-120b",
            "@cf/qwen/qwen3.8-27b",
            "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            "@cf/zai-org/glm-4.7-flash",
            "@cf/meta/llama-4-scout-17b-16e-instruct",
            "@cf/google/gemma-4-26b-a4b-it",
        ],
        "dailyLimit": 500,
        "rpmLimit": 30,
        "quotaNote": "每天 10,000 Neurons 永久免费，含 Qwen3.8-27B / Llama 4 / GPT-OSS 120B / Gemma 4",
        "localEnvKeys": ["CLOUDFLARE_API_TOKEN", "CF_API_TOKEN"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "opencode-zen",
        "name": "OpenCode Zen",
        "region": "global",
        "regionLabel": "海外编程",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "20模型",
        "planStyle": "pro",
        "baseUrl": "https://opencode.ai/zen/v1",
        "portalUrl": "https://opencode.ai/auth",
        "defaultModel": "big-pickle",
        "freeModels": [
            "big-pickle",
            "mimo-v2.6-flash-free",
            "deepseek-v4.1-flash-free",
            "nemotron-3.5-lightning-free",
        ],
        "dailyLimit": 500,
        "rpmLimit": 20,
        "quotaNote": "免绑卡编程与推理免费模型集合，终端友好",
        "localEnvKeys": ["OPENCODE_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding"],
    },
    {
        "providerId": "deepseek",
        "name": "DeepSeek 开放平台",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "freeTier": False,
        "tierBadge": "超低价直充",
        "planStyle": "pro",
        "baseUrl": "https://api.deepseek.com/v1",
        "portalUrl": "https://platform.deepseek.com/api_keys",
        "defaultModel": "deepseek-chat",
        "freeModels": ["deepseek-chat", "deepseek-reasoner"],
        "dailyLimit": 5000,
        "rpmLimit": 60,
        "quotaNote": "官方微信/支付宝 ¥10 起充，DeepSeek-V3/R1 缓存命中极低价",
        "localEnvKeys": ["DEEPSEEK_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "moonshot",
        "name": "Kimi · Moonshot",
        "region": "cn",
        "regionLabel": "国内直连",
        "cnDirect": True,
        "noCard": True,
        "freeTier": False,
        "tierBadge": "长文本直充",
        "planStyle": "plus",
        "baseUrl": "https://api.moonshot.cn/v1",
        "portalUrl": "https://platform.moonshot.cn/console/api-keys",
        "defaultModel": "moonshot-v1-8k",
        "freeModels": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "dailyLimit": 2000,
        "rpmLimit": 30,
        "quotaNote": "国内直连微信/支付宝充值，长上下文与 Kimi K2 主力",
        "localEnvKeys": ["MOONSHOT_API_KEY", "KIMI_API_KEY"],
        "extraHeaders": {},
        "capabilities": ["chat", "coding", "tools", "agent"],
    },
    {
        "providerId": "custom",
        "name": "自定义 OpenAI 兼容通道",
        "region": "agg",
        "regionLabel": "自定义",
        "cnDirect": False,
        "noCard": True,
        "tierBadge": "CUSTOM",
        "planStyle": "free",
        "baseUrl": "https://api.openai.com/v1",
        "portalUrl": "",
        "defaultModel": "gpt-4o-mini",
        "freeModels": [],
        "dailyLimit": 1000,
        "rpmLimit": 30,
        "quotaNote": "支持任意 OpenAI /v1/chat/completions 兼容平台（如 Kilo Code / AIHubMix / 本地 Ollama）",
        "localEnvKeys": [],
        "extraHeaders": {},
        "capabilities": ["chat", "coding"],
    },
]

# Official per-provider recharge / billing metadata (strictly official portals — users always complete payment themselves)
PROVIDER_BILLING: dict[str, dict[str, Any]] = {
    "siliconflow": {
        "rechargeUrl": "https://cloud.siliconflow.cn/expensebill",
        "billingUrl": "https://cloud.siliconflow.cn/expensebill",
        "methods": ["支付宝", "微信支付"],
        "cnPay": True,
        "supportsBalanceApi": True,
        "supportsPaidFallback": True,
        "minTopup": "¥10 起",
        "currency": "CNY",
        "estCnyPer1MTokens": 1.6,
        "paidModel": "deepseek-ai/DeepSeek-V3",
        "priceNote": "7B/9B 开源模型永久免费；微信/支付宝 ¥10 起充，解锁满血 DeepSeek-V3/R1",
    },
    "deepseek": {
        "rechargeUrl": "https://platform.deepseek.com/top_up",
        "billingUrl": "https://platform.deepseek.com/usage",
        "methods": ["支付宝", "微信支付"],
        "cnPay": True,
        "supportsBalanceApi": True,
        "supportsPaidFallback": True,
        "minTopup": "¥10 起",
        "currency": "CNY",
        "estCnyPer1MTokens": 2.0,
        "paidModel": "deepseek-chat",
        "priceNote": "性价比标杆，微信/支付宝实时到账，缓存命中低至 ¥0.5/百万Tok",
    },
    "openrouter": {
        "rechargeUrl": "https://openrouter.ai/settings/credits",
        "billingUrl": "https://openrouter.ai/activity",
        "methods": ["支付宝 Alipay", "信用卡", "Crypto"],
        "cnPay": True,
        "supportsBalanceApi": True,
        "supportsPaidFallback": True,
        "minTopup": "$5 起（充 $10 提至 1000 次/天免费）",
        "currency": "USD",
        "estCnyPer1MTokens": 3.8,
        "paidModel": "google/gemini-2.5-flash",
        "priceNote": "支持支付宝直充美元！累计充 $10 永久解锁 :free 每天 1,000 次并可调 300+ 模型",
    },
    "zhipu": {
        "rechargeUrl": "https://bigmodel.cn/finance-center/finance/recharge",
        "billingUrl": "https://bigmodel.cn/finance-center/finance/overview",
        "methods": ["支付宝", "微信支付", "对公"],
        "cnPay": True,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "¥10 起 / 资源包",
        "currency": "CNY",
        "estCnyPer1MTokens": 2.5,
        "paidModel": "glm-4-plus",
        "priceNote": "GLM-4-Flash 永久免费；充余额或资源包可切 GLM-4-Plus / 4.5 旗舰",
    },
    "dashscope": {
        "rechargeUrl": "https://billing-cost.console.aliyun.com/home",
        "billingUrl": "https://bailian.console.aliyun.com/?tab=model#/model-usage",
        "methods": ["支付宝", "微信支付", "网银"],
        "cnPay": True,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "按量 / ¥10 起",
        "currency": "CNY",
        "estCnyPer1MTokens": 2.0,
        "paidModel": "qwen-plus",
        "priceNote": "新模型赠 100 万 Token；阿里云余额按量无缝续调 Qwen-Plus / Qwen-Max",
    },
    "volcengine-ark": {
        "rechargeUrl": "https://console.volcengine.com/finance/recharge",
        "billingUrl": "https://console.volcengine.com/finance/overview",
        "methods": ["支付宝", "微信支付", "对公"],
        "cnPay": True,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "按量 / ¥10 起",
        "currency": "CNY",
        "estCnyPer1MTokens": 1.5,
        "paidModel": "deepseek-v4-1-flash-261214",
        "priceNote": "主力模型各赠 50 万免费 Token；豆包按量极低价，微信/支付宝直充",
    },
    "tencent-tokenhub": {
        "rechargeUrl": "https://console.cloud.tencent.com/tokenhub/open-management",
        "billingUrl": "https://console.cloud.tencent.com/tokenhub/overview",
        "methods": ["微信支付", "支付宝", "腾讯云余额"],
        "cnPay": True,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "免费体验 / 按量",
        "currency": "CNY",
        "estCnyPer1MTokens": 1.2,
        "paidModel": "hy4",
        "priceNote": "控制台可领 70+ 模型大额免费体验额度，未开通按量计费时用完即停绝不扣费",
    },
    "moonshot": {
        "rechargeUrl": "https://platform.moonshot.cn/console/pay",
        "billingUrl": "https://platform.moonshot.cn/console/account",
        "methods": ["支付宝", "微信支付"],
        "cnPay": True,
        "supportsBalanceApi": True,
        "supportsPaidFallback": True,
        "minTopup": "¥50 起",
        "currency": "CNY",
        "estCnyPer1MTokens": 10.0,
        "paidModel": "moonshot-v1-8k",
        "priceNote": "Kimi 长文本与 K2 专用，支持实时余额接口查询与微信/支付宝直充",
    },
    "modelscope": {
        "rechargeUrl": "https://modelscope.cn/my/overview",
        "billingUrl": "https://modelscope.cn/my/myaccesstoken",
        "methods": ["免费 2,000 次/天"],
        "cnPay": True,
        "supportsBalanceApi": False,
        "supportsPaidFallback": False,
        "minTopup": "免费无需充值",
        "currency": "CNY",
        "estCnyPer1MTokens": 0.0,
        "paidModel": "",
        "priceNote": "每天 2,000 次免费 API；如需更高并发可无缝切阿里云百炼",
    },
    "groq": {
        "rechargeUrl": "https://console.groq.com/settings/billing",
        "billingUrl": "https://console.groq.com/settings/billing",
        "methods": ["Stripe 信用卡"],
        "cnPay": False,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "按量绑卡",
        "currency": "USD",
        "estCnyPer1MTokens": 2.0,
        "paidModel": "llama-3.3-70b-versatile",
        "priceNote": "免费层 1,000 次/天；绑卡升 Developer 档解锁 10 倍 LPU 极速并发",
    },
    "gemini": {
        "rechargeUrl": "https://aistudio.google.com/billing",
        "billingUrl": "https://aistudio.google.com/billing",
        "methods": ["Google Cloud 信用卡"],
        "cnPay": False,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "按量绑卡",
        "currency": "USD",
        "estCnyPer1MTokens": 1.8,
        "paidModel": "gemini-2.5-flash",
        "priceNote": "免费层已含 1M 上下文；绑定 GCP 结算账号可解锁高 RPM 付费档",
    },
    "mistral": {
        "rechargeUrl": "https://console.mistral.ai/billing",
        "billingUrl": "https://console.mistral.ai/billing",
        "methods": ["Stripe 信用卡"],
        "cnPay": False,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "按量绑卡",
        "currency": "USD",
        "estCnyPer1MTokens": 2.2,
        "paidModel": "mistral-small-latest",
        "priceNote": "Experiment 免费档；绑卡升级 Scale 档高并发调用 Codestral",
    },
    "nvidia-nim": {
        "rechargeUrl": "https://build.nvidia.com/settings/api-keys",
        "billingUrl": "https://build.nvidia.com/settings/api-keys",
        "methods": ["个人免费 40 RPM"],
        "cnPay": False,
        "supportsBalanceApi": False,
        "supportsPaidFallback": False,
        "minTopup": "免费无需充值",
        "currency": "USD",
        "estCnyPer1MTokens": 0.0,
        "paidModel": "",
        "priceNote": "85+ 开源模型个人免费调试，最高 40 RPM",
    },
    "cerebras": {
        "rechargeUrl": "https://cloud.cerebras.ai/platform/",
        "billingUrl": "https://cloud.cerebras.ai/platform/",
        "methods": ["Stripe 信用卡"],
        "cnPay": False,
        "supportsBalanceApi": False,
        "supportsPaidFallback": True,
        "minTopup": "按量绑卡",
        "currency": "USD",
        "estCnyPer1MTokens": 2.5,
        "paidModel": "llama-3.3-70b",
        "priceNote": "Wafer-scale 芯片极速免费推理；付费 Developer 档超高吞吐",
    },
    "huggingface": {
        "rechargeUrl": "https://huggingface.co/settings/billing",
        "billingUrl": "https://huggingface.co/settings/billing",
        "methods": ["Stripe 信用卡"],
        "cnPay": False,
        "supportsBalanceApi": True,
        "supportsPaidFallback": True,
        "minTopup": "$9/月 PRO",
        "currency": "USD",
        "estCnyPer1MTokens": 3.0,
        "paidModel": "",
        "priceNote": "PRO 订阅解锁 20x 开源推理额度与 ZeroGPU Spaces",
    },
}


def get_provider_billing(provider_id: str) -> dict[str, Any]:
    return dict(PROVIDER_BILLING.get(provider_id) or {
        "rechargeUrl": "",
        "billingUrl": "",
        "methods": [],
        "cnPay": False,
        "supportsBalanceApi": False,
        "supportsPaidFallback": False,
        "minTopup": "",
        "currency": "CNY",
        "estCnyPer1MTokens": 2.0,
        "paidModel": "",
        "priceNote": "",
    })


def _load_custom_provider_presets() -> None:
    """Load drop-in custom provider/channel definitions from providers/custom.d/*.json."""
    if not CUSTOM_PROVIDERS_DIR.is_dir():
        return
    existing_idx = {p["providerId"]: i for i, p in enumerate(PROVIDER_PRESETS)}
    for fp in sorted(CUSTOM_PROVIDERS_DIR.glob("*.json")):
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        items = raw if isinstance(raw, list) else [raw]
        for item in items:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("providerId") or "").strip()
            if not pid or not item.get("baseUrl"):
                continue
            billing_override = item.pop("billing", None)
            if isinstance(billing_override, dict):
                PROVIDER_BILLING[pid] = {**get_provider_billing(pid), **billing_override}
            preset_obj = {
                "providerId": pid,
                "name": str(item.get("name") or pid),
                "region": str(item.get("region") or "global"),
                "regionLabel": str(item.get("regionLabel") or "自定义渠道"),
                "cnDirect": bool(item.get("cnDirect", False)),
                "noCard": bool(item.get("noCard", True)),
                "freeTier": item.get("freeTier", True),
                "tierBadge": str(item.get("tierBadge") or "CHANNEL"),
                "planStyle": str(item.get("planStyle") or "pro"),
                "baseUrl": str(item.get("baseUrl")).strip().rstrip("/"),
                "portalUrl": str(item.get("portalUrl") or "").strip(),
                "defaultModel": str(item.get("defaultModel") or ((item.get("freeModels") or [""])[0])),
                "freeModels": list(item.get("freeModels") or []),
                "dailyLimit": int(item.get("dailyLimit") or 1000),
                "rpmLimit": int(item.get("rpmLimit") or 30),
                "quotaNote": str(item.get("quotaNote") or ""),
                "localEnvKeys": list(item.get("localEnvKeys") or []),
                "extraHeaders": dict(item.get("extraHeaders") or {}),
                "capabilities": list(item.get("capabilities") or ["chat"]),
            }
            if pid in existing_idx:
                PROVIDER_PRESETS[existing_idx[pid]] = preset_obj
            else:
                # Insert before fallback "custom" entry if present
                insert_at = existing_idx.get("custom", len(PROVIDER_PRESETS))
                PROVIDER_PRESETS.insert(insert_at, preset_obj)
                existing_idx = {p["providerId"]: i for i, p in enumerate(PROVIDER_PRESETS)}


def reload_custom_provider_presets() -> dict[str, Any]:
    """Reload drop-in providers/custom.d/*.json into PRESET_BY_ID without restarting server."""
    with _LOCK:
        _load_custom_provider_presets()
        for _pr in PROVIDER_PRESETS:
            _pr["billing"] = get_provider_billing(_pr["providerId"])
        PRESET_BY_ID.clear()
        PRESET_BY_ID.update({p["providerId"]: p for p in PROVIDER_PRESETS})
        return {"ok": True, "presetCount": len(PROVIDER_PRESETS)}


_load_custom_provider_presets()

for _pr in PROVIDER_PRESETS:
    _pr["billing"] = get_provider_billing(_pr["providerId"])

PRESET_BY_ID: dict[str, dict[str, Any]] = {p["providerId"]: p for p in PROVIDER_PRESETS}


def now_shanghai() -> dt.datetime:
    return dt.datetime.now(SHANGHAI_TZ)


def iso_now() -> str:
    return now_shanghai().isoformat(timespec="seconds")


def today_key() -> str:
    return now_shanghai().strftime("%Y-%m-%d")


def mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if s.lower() in ("no-key", "none", "keyless"):
        return "免 Key 匿名"
    if len(s) <= 8:
        return s[:2] + "•••" + s[-2:]
    return s[:5] + "••••" + s[-4:]


def _atomic_write(path: Path, data: Any, *, restrict_permissions: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{time.time_ns()}")
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if restrict_permissions and os.name == "posix":
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    else:
        tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    if restrict_permissions and os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _skip_placeholder(val: str) -> bool:
    s = (val or "").strip()
    if not s:
        return True
    low = s.lower()
    return low.startswith("your_") or low.startswith("your-") or low in ("changeme", "todo", "xxx", "none", "null")


def read_local_env_secrets() -> dict[str, str]:
    """Read local keys from standalone .env, ~/.tokenspring/.env, optional TOKENSPRING_ENV_FILES, and optional TOKENSPRING_KEYS_JSON."""
    found: dict[str, str] = {}
    env_paths: list[Path] = [
        Path.home() / ".tokenspring" / ".env",
        PROJECT_DIR / ".env",
    ]
    extra_env = (os.environ.get("TOKENSPRING_ENV_FILES") or "").strip()
    if extra_env:
        for seg in extra_env.split(","):
            seg = seg.strip()
            if seg:
                env_paths.append(Path(seg).expanduser())
    for env_path in env_paths:
        if env_path.is_file():
            try:
                for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k and not _skip_placeholder(v):
                        found[k] = v
            except Exception:
                pass
    keys_json_env = (os.environ.get("TOKENSPRING_KEYS_JSON") or "").strip()
    keys_path = Path(keys_json_env).expanduser() if keys_json_env else KEYS_PATH
    if keys_path and keys_path.is_file():
        try:
            d = json.loads(keys_path.read_text(encoding="utf-8"))
            for item in d.get("variables") or []:
                if isinstance(item, dict):
                    k = str(item.get("key") or item.get("name") or "").strip()
                    v = str(item.get("value") or "").strip()
                    if k and not _skip_placeholder(v):
                        found[k] = v
        except Exception:
            pass
    return found


# Providers where free quotas or RPM limits are scoped per-model (1 model hitting 402/429 does NOT kill the other models!)
PER_MODEL_QUOTA_PROVIDERS: frozenset[str] = frozenset({
    "tencent-tokenhub",
    "dashscope",
    "volcengine-ark",
    "ovhcloud-ai-endpoints",
    "openrouter",
    "modelscope",
    "gemini",
    "groq",
    "nvidia-nim",
    "kilo-code",
    "blockrun",
    "vercel-ai-gateway",
})

# Quota reset lifecycle tiers (used by `daily_quota_first` scheduling so use-it-or-lose-it daily quotas are consumed first!)
QUOTA_RESET_TIER: dict[str, str] = {
    "modelscope": "daily_reset",
    "openrouter": "daily_reset",
    "groq": "daily_reset",
    "gemini": "daily_reset",
    "nvidia-nim": "daily_reset",
    "kilo-code": "daily_reset",
    "ovhcloud-ai-endpoints": "daily_reset",
    "blockrun": "daily_reset",
    "pollinations": "daily_reset",
    "vercel-ai-gateway": "daily_reset",
    "cerebras": "paid",
    "cloudflare-workers-ai": "daily_reset",
    "opencode-zen": "daily_reset",
    "amd-token-factory": "daily_reset",
    "sensenova": "daily_reset",
    "qiniu-conatus": "daily_reset",
    "moark": "daily_reset",
    "aihubmix": "paid",
    "vaaya": "daily_reset",
    "crowllm": "daily_reset",
    "freeinference": "daily_reset",
    "supertoken": "daily_reset",
    "clod": "daily_reset",
    "cohere": "daily_reset",
    "inferaft": "daily_reset",
    "longcat": "daily_reset",
    "yingsuan": "daily_reset",
    "gonka-broker": "daily_reset",
    "inferall": "daily_reset",
    "bazaarlink": "daily_reset",
    "orcarouter": "daily_reset",
    "meganova": "daily_reset",
    "opper": "daily_reset",
    "tokenrouter": "daily_reset",
    "tencent-tokenhub": "expiring_grant",
    "dashscope": "expiring_grant",
    "volcengine-ark": "expiring_grant",
    "alibaba-model-studio": "expiring_grant",
    "byteplus-modelark": "expiring_grant",
    "baidu-qianfan": "expiring_grant",
    "huawei-maas": "expiring_grant",
    "xiaomi-mimo": "expiring_grant",
    "hackrouter": "expiring_grant",
    "zhipu": "permanent_free",
    "siliconflow": "permanent_free",
    "iflytek-spark": "permanent_free",
    "deepseek": "paid",
    "moonshot": "paid",
    "huggingface": "paid",
    "mistral": "paid",
    "runcrate": "paid",
}

# Verified retired / paid-only API providers: never surface as free-tier opportunities,
# never show in "claim free key" pickers, and never allow in auto:free.
RETIRED_FREE_PROVIDER_REASONS: dict[str, str] = {
    "mistral": "官方 Free 计划已改为仅限 Vibe，标准 API 必须开启 pay-as-you-go 付费（实测 HTTP 402）",
    "runcrate": "实测新号返回 HTTP 402 Free requests are off，需充值 $20 才能调用",
    "aihubmix": "实测未充值账号仅限试用 10 次，满 10 次即返回拒答并要求充值（非持续免费额度）",
    "cerebras": "实测新号 API 未激活，必须先添加付款方式才解锁 $5 试用额度",
    "sambanova": "实测新号强制经 Payment 绑卡流程后才能进入 API Keys 控制台",
    "infron": "实测调用 :free 模型返回 HTTP 429，要求 Team 余额大于 $4.50 才放行",
    "llm7-io": "实测控制台已要求先充值 $5 余额才允许新建 API Key",
    "aion-labs": "实测免费层必须先在 Stripe 绑定验证信用卡才激活 API Key",
    "axforge": "实测免费层需先绑定信用卡验证才放行",
    "ollama-cloud": "实测已改为纯 Pay-as-you-go / 订阅制，余额 $0 调用所有云端模型均返回 HTTP 402",
    "deepseek": "纯付费充值渠道，无永久免费 API 额度",
    "moonshot": "纯付费充值渠道，无永久免费 API 额度",
    "huggingface": "Serverless 推理需付费额度或 PRO 订阅",
}


def get_retired_free_reason(provider_id: str) -> str:
    pid = str(provider_id or "").strip().lower()
    if pid in RETIRED_FREE_PROVIDER_REASONS:
        return RETIRED_FREE_PROVIDER_REASONS[pid]
    preset = PRESET_BY_ID.get(pid) or PRESET_BY_ID.get(str(provider_id or "").strip())
    if isinstance(preset, dict) and preset.get("freeTier") is False:
        return str(preset.get("quotaNote") or "该渠道已标记为付费/无免费 API 额度")
    return ""


def is_retired_or_paid_provider(provider_id: str) -> bool:
    return bool(get_retired_free_reason(provider_id))


def get_quota_reset_tier(provider_id: str) -> str:
    pid = str(provider_id or "").strip()
    if pid in QUOTA_RESET_TIER:
        return QUOTA_RESET_TIER[pid]
    preset = PRESET_BY_ID.get(pid) or {}
    if preset.get("freeTier") is False:
        return "paid"
    return "daily_reset"


def get_available_models(acc: dict[str, Any], now_ts: float | None = None) -> list[str]:
    """Return ordered list of non-exhausted models on an account (defaultModel first)."""
    now = float(now_ts if now_ts is not None else time.time())
    ex = acc.get("exhaustedModels") if isinstance(acc.get("exhaustedModels"), dict) else {}
    ordered: list[str] = []
    seen: set[str] = set()
    for m in [acc.get("defaultModel")] + list(acc.get("models") or []):
        ms = str(m or "").strip()
        if not ms or ms in seen:
            continue
        seen.add(ms)
        if float(ex.get(ms) or 0.0) <= now:
            ordered.append(ms)
    return ordered


def mark_account_model_cooldown(account_id: str, model_id: str, cooldown_sec: int, *, promote_next: bool = False) -> str:
    """Mark a single model on an account cooled down / exhausted without killing its sibling models.
    When `promote_next=True` and `model_id` was `defaultModel`, promotes the next live model to `defaultModel`.
    Returns the promoted model ID (or empty string).
    """
    mid = str(model_id or "").strip()
    if not mid or cooldown_sec <= 0:
        return ""
    promoted = ""
    now_ts = time.time()
    until_ts = now_ts + int(cooldown_sec)
    with _LOCK:
        data = load_pool_raw()
        for a in data["accounts"]:
            if a["id"] != account_id:
                continue
            ex = a.get("exhaustedModels") if isinstance(a.get("exhaustedModels"), dict) else {}
            # Prune expired entries
            ex = {k: float(v) for k, v in ex.items() if float(v or 0.0) > now_ts}
            ex[mid] = until_ts
            a["exhaustedModels"] = ex
            if promote_next and a.get("defaultModel") == mid:
                avail = get_available_models(a, now_ts=now_ts)
                if avail:
                    a["defaultModel"] = avail[0]
                    promoted = avail[0]
            break
        save_pool_raw(data)
    return promoted


DEFAULT_MODEL_ALIASES: dict[str, str] = {
    "claude-*": "auto:agent",
    "gpt-4*": "auto:agent",
    "gpt-5*": "auto:agent",
    "o1*": "auto:agent",
    "o3*": "auto:agent",
    "o4*": "auto:agent",
    "codex*": "auto:agent",
}


def load_settings() -> dict[str, Any]:
    global _SETTINGS_CACHE
    with _LOCK:
        if SETTINGS_PATH.is_file():
            try:
                st = SETTINGS_PATH.stat()
                key = (str(SETTINGS_PATH), st.st_mtime_ns, st.st_size)
                if _SETTINGS_CACHE is not None and _SETTINGS_CACHE[0] == key:
                    return json.loads(_SETTINGS_CACHE[1])
            except OSError:
                pass
        default = {
            "schemaVersion": 1,
            "gatewayEnabled": True,
            "gatewayApiKey": "sk-tokenspring-local",
            "requireAuth": False,
            "strategy": "priority_round_robin",  # priority_round_robin | lowest_latency | least_used | cn_first
            "cooldownSeconds429": 90,
            "cooldownSecondsError": 45,
            "maxRetries": 4,
            "requestTimeoutSec": 45,
            "defaultConcurrency": 3,
            "theme": "dark",
            "themeColor": "wodeapp",
            "paidFallbackEnabled": False,
            "dailyPaidBudgetCny": 5.0,
            "dailyPaidCallsLimit": 200,
            "alertsEnabled": True,
            "alertWebhookUrl": "",
            "healthyRefreshMinutes": 90,
            "radarAutoScanHours": 12,
            "discoveryAutoScanHours": 6,
            "discoveryAutoEnrollKeyless": True,
            "snifferEnabled": True,
            "snifferFastIntervalMin": 10,
            "snifferCommunityIntervalMin": 20,
            "snifferAiExtractEnabled": True,
            "snifferDesktopNotify": True,
            "snifferMinNotifyScore": 72,
            "minModelQualityTier": "A",  # S | A | B
            "blockedModelPatterns": list(model_quality.DEFAULT_BLOCKED_MODEL_PATTERNS),
            "autoHealOnChat404": True,
            "fallbackOnExplicitModelError": True,
            "maxGlobalInFlight": 16,
            "maxBatchInFlight": 4,
            "maxQueueDepth": 64,
            "maxConcurrentBatchJobs": 2,
            "modelAliases": dict(DEFAULT_MODEL_ALIASES),
        }
        cur = _read_json(SETTINGS_PATH, {})
        if not isinstance(cur, dict):
            cur = {}
        merged = {**default, **cur}
        if not isinstance(merged.get("modelAliases"), dict) or not merged["modelAliases"]:
            merged["modelAliases"] = dict(DEFAULT_MODEL_ALIASES)
        if not SETTINGS_PATH.is_file():
            _atomic_write(SETTINGS_PATH, merged)
        try:
            st = SETTINGS_PATH.stat()
            _SETTINGS_CACHE = ((str(SETTINGS_PATH), st.st_mtime_ns, st.st_size), json.dumps(merged, ensure_ascii=False))
        except OSError:
            _SETTINGS_CACHE = None
        return merged


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    global _SETTINGS_CACHE
    with _LOCK:
        cur = load_settings()
        allowed = {
            "gatewayEnabled",
            "gatewayApiKey",
            "requireAuth",
            "strategy",
            "cooldownSeconds429",
            "cooldownSecondsError",
            "maxRetries",
            "requestTimeoutSec",
            "defaultConcurrency",
            "theme",
            "themeColor",
            "paidFallbackEnabled",
            "dailyPaidBudgetCny",
            "dailyPaidCallsLimit",
            "alertsEnabled",
            "alertWebhookUrl",
            "healthyRefreshMinutes",
            "radarAutoScanHours",
            "discoveryAutoScanHours",
            "discoveryAutoEnrollKeyless",
            "snifferEnabled",
            "snifferFastIntervalMin",
            "snifferCommunityIntervalMin",
            "snifferAiExtractEnabled",
            "snifferDesktopNotify",
            "snifferMinNotifyScore",
            "minModelQualityTier",
            "blockedModelPatterns",
            "autoHealOnChat404",
            "fallbackOnExplicitModelError",
            "maxGlobalInFlight",
            "maxBatchInFlight",
            "maxQueueDepth",
            "maxConcurrentBatchJobs",
            "modelAliases",
        }
        for k, v in patch.items():
            if k in allowed:
                cur[k] = v
        if isinstance(cur.get("modelAliases"), dict):
            cur["modelAliases"] = {
                str(k).strip(): str(v).strip()
                for k, v in cur["modelAliases"].items()
                if str(k).strip() and str(v).strip()
            }
        else:
            cur["modelAliases"] = dict(DEFAULT_MODEL_ALIASES)
        if cur.get("strategy") not in ("priority_round_robin", "daily_quota_first", "lowest_latency", "least_used", "cn_first"):
            cur["strategy"] = "priority_round_robin"
        cur["fallbackOnExplicitModelError"] = bool(cur.get("fallbackOnExplicitModelError", True))
        cur["cooldownSeconds429"] = max(10, min(3600, int(cur.get("cooldownSeconds429") or 90)))
        cur["cooldownSecondsError"] = max(5, min(1800, int(cur.get("cooldownSecondsError") or 45)))
        cur["maxRetries"] = max(1, min(10, int(cur.get("maxRetries") or 4)))
        cur["requestTimeoutSec"] = max(8, min(180, int(cur.get("requestTimeoutSec") or 45)))
        cur["defaultConcurrency"] = max(1, min(12, int(cur.get("defaultConcurrency") or 3)))
        cur["paidFallbackEnabled"] = bool(cur.get("paidFallbackEnabled", False))
        cur["alertsEnabled"] = bool(cur.get("alertsEnabled", True))
        cur["alertWebhookUrl"] = str(cur.get("alertWebhookUrl") or "").strip()[:400]
        cur["healthyRefreshMinutes"] = max(15, min(1440, int(cur.get("healthyRefreshMinutes") or 90)))
        cur["radarAutoScanHours"] = max(1, min(168, int(cur.get("radarAutoScanHours") or 12)))
        cur["discoveryAutoScanHours"] = max(1, min(168, int(cur.get("discoveryAutoScanHours") or 6)))
        cur["discoveryAutoEnrollKeyless"] = bool(cur.get("discoveryAutoEnrollKeyless", True))
        cur["snifferEnabled"] = bool(cur.get("snifferEnabled", True))
        cur["snifferFastIntervalMin"] = max(3, min(120, int(cur.get("snifferFastIntervalMin") or 10)))
        cur["snifferCommunityIntervalMin"] = max(5, min(240, int(cur.get("snifferCommunityIntervalMin") or 20)))
        cur["snifferAiExtractEnabled"] = bool(cur.get("snifferAiExtractEnabled", True))
        cur["snifferDesktopNotify"] = bool(cur.get("snifferDesktopNotify", True))
        cur["snifferMinNotifyScore"] = max(40, min(98, int(cur.get("snifferMinNotifyScore") or 72)))
        mt = str(cur.get("minModelQualityTier") or "A").strip().upper()
        cur["minModelQualityTier"] = mt if mt in model_quality.VALID_MIN_TIERS else "A"
        raw_bp = cur.get("blockedModelPatterns")
        if isinstance(raw_bp, str):
            raw_bp = [x.strip() for x in re.split(r"[,;\n]+", raw_bp) if x.strip()]
        if isinstance(raw_bp, list):
            cur["blockedModelPatterns"] = [str(x).strip() for x in raw_bp if str(x).strip()][:60]
        else:
            cur["blockedModelPatterns"] = list(model_quality.DEFAULT_BLOCKED_MODEL_PATTERNS)
        cur["autoHealOnChat404"] = bool(cur.get("autoHealOnChat404", True))
        try:
            cur["dailyPaidBudgetCny"] = round(max(0.5, min(500.0, float(cur.get("dailyPaidBudgetCny") or 5.0))), 2)
        except Exception:
            cur["dailyPaidBudgetCny"] = 5.0
        cur["dailyPaidCallsLimit"] = max(1, min(5000, int(cur.get("dailyPaidCallsLimit") or 200)))
        _atomic_write(SETTINGS_PATH, cur)
        try:
            st = SETTINGS_PATH.stat()
            _SETTINGS_CACHE = ((str(SETTINGS_PATH), st.st_mtime_ns, st.st_size), json.dumps(cur, ensure_ascii=False))
        except OSError:
            _SETTINGS_CACHE = None
        return cur


def _key_fingerprint(provider_id: str, api_key: str) -> str:
    return hashlib.sha1(f"{provider_id}:{(api_key or '').strip()}".encode("utf-8")).hexdigest()[:16]


def _normalize_account(raw: dict[str, Any]) -> dict[str, Any]:
    pid = str(raw.get("providerId") or "custom").strip()
    preset = PRESET_BY_ID.get(pid) or PRESET_BY_ID["custom"]
    today = today_key()
    usage_day = str(raw.get("usageDay") or "")
    used_today = int(raw.get("usedToday") or 0) if usage_day == today else 0
    tokens_today = int(raw.get("tokensToday") or 0) if usage_day == today else 0
    errors_today = int(raw.get("errorsToday") or 0) if usage_day == today else 0

    models = raw.get("models")
    if not isinstance(models, list) or not models:
        models = list(preset.get("freeModels") or [])
    default_model = str(raw.get("defaultModel") or (models[0] if models else preset.get("defaultModel") or "")).strip()
    if default_model and default_model not in models:
        models = [default_model] + models

    raw_caps = list(raw.get("capabilities") or preset.get("capabilities") or ["chat"])
    for pc in preset.get("capabilities") or []:
        if pc in ("tools", "agent") and pc not in raw_caps:
            raw_caps.append(pc)

    now_norm = time.time()
    raw_ex = raw.get("exhaustedModels")
    exhausted_models: dict[str, float] = {}
    if isinstance(raw_ex, dict):
        for mk, mv in raw_ex.items():
            try:
                fv = float(mv or 0.0)
                if mk and fv > now_norm:
                    exhausted_models[str(mk).strip()] = fv
            except Exception:
                continue

    return {
        "id": str(raw.get("id") or f"acc_{uuid.uuid4().hex[:10]}"),
        "providerId": pid,
        "providerName": str(raw.get("providerName") or preset["name"]),
        "alias": str(raw.get("alias") or f"{preset['name']} #1").strip(),
        "region": str(raw.get("region") or preset["region"]),
        "regionLabel": str(raw.get("regionLabel") or preset["regionLabel"]),
        "cnDirect": bool(raw.get("cnDirect", preset["cnDirect"])),
        "noCard": bool(raw.get("noCard", preset["noCard"])),
        "tierBadge": str(raw.get("tierBadge") or preset["tierBadge"]),
        "planStyle": str(raw.get("planStyle") or preset["planStyle"]),
        "baseUrl": str(raw.get("baseUrl") or preset["baseUrl"]).strip().rstrip("/"),
        "portalUrl": str(raw.get("portalUrl") or preset.get("portalUrl") or "").strip(),
        "apiKey": str(raw.get("apiKey") or "").strip(),
        "keySource": str(raw.get("keySource") or "manual"),  # manual | local_env | batch_import
        "keyEnvName": str(raw.get("keyEnvName") or ""),
        "defaultModel": default_model,
        "models": [str(m).strip() for m in models if str(m).strip()][:30],
        "exhaustedModels": exhausted_models,
        "modelRotation": bool(raw.get("modelRotation", pid in PER_MODEL_QUOTA_PROVIDERS)),
        "dailyLimit": max(1, int(raw.get("dailyLimit") or preset.get("dailyLimit") or 500)),
        "rpmLimit": max(1, int(raw.get("rpmLimit") or preset.get("rpmLimit") or 20)),
        "priority": max(1, min(100, int(raw.get("priority") or 70))),
        "enabled": bool(raw.get("enabled", True)),
        "inPool": bool(raw.get("inPool", True)),
        "paidFallbackAllowed": bool(raw.get("paidFallbackAllowed", pid in ("deepseek", "moonshot"))),
        "paidModel": str(raw.get("paidModel") or get_provider_billing(pid).get("paidModel") or default_model).strip(),
        "isActivePrimary": bool(raw.get("isActivePrimary", False)),
        "tags": [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()][:8],
        "note": str(raw.get("note") or "").strip()[:240],
        "extraHeaders": dict(raw.get("extraHeaders") or preset.get("extraHeaders") or {}),
        "capabilities": raw_caps,
        "usageDay": today,
        "usedToday": used_today,
        "tokensToday": tokens_today,
        "errorsToday": errors_today,
        "totalCalls": int(raw.get("totalCalls") or 0),
        "totalSuccess": int(raw.get("totalSuccess") or 0),
        "totalTokens": int(raw.get("totalTokens") or 0),
        "lastLatencyMs": int(raw.get("lastLatencyMs") or 0),
        "ewmaLatencyMs": int(raw.get("ewmaLatencyMs") or raw.get("lastLatencyMs") or 0),
        "lastStatus": str(raw.get("lastStatus") or "untested"),  # healthy | cooldown | error | untested
        "lastError": str(raw.get("lastError") or "")[:240],
        "lastErrorCode": int(raw.get("lastErrorCode") or 0),
        "consecutiveFailures": int(raw.get("consecutiveFailures") or 0),
        "nextPatrolAt": float(raw.get("nextPatrolAt") or 0.0),
        "rateLimitRemainingReq": raw.get("rateLimitRemainingReq"),
        "rateLimitResetAt": float(raw.get("rateLimitResetAt") or 0.0),
        "lastUsedAt": str(raw.get("lastUsedAt") or ""),
        "lastTestedAt": str(raw.get("lastTestedAt") or ""),
        "cooldownUntil": float(raw.get("cooldownUntil") or 0.0),
        "balanceInfo": dict(raw.get("balanceInfo") or {}) if isinstance(raw.get("balanceInfo"), dict) else {},
        "createdAt": str(raw.get("createdAt") or iso_now()),
    }


def load_pool_raw() -> dict[str, Any]:
    global _POOL_CACHE
    with _LOCK:
        today = today_key()
        if POOL_PATH.is_file():
            try:
                st = POOL_PATH.stat()
                key = (str(POOL_PATH), st.st_mtime_ns, st.st_size, today)
                if _POOL_CACHE is not None and _POOL_CACHE[0] == key:
                    return json.loads(_POOL_CACHE[1])
            except OSError:
                pass
        else:
            data = {"schemaVersion": 1, "updatedAt": iso_now(), "accounts": []}
            _atomic_write(POOL_PATH, data)
            # First boot: auto-import safe free-tier local keys (OpenRouter, Gemini, Zhipu, etc.)
            auto_import_local_keys(initial_boot=True)
        data = _read_json(POOL_PATH, {"schemaVersion": 1, "updatedAt": "", "accounts": []})
        accs = [_normalize_account(a) for a in (data.get("accounts") or []) if isinstance(a, dict)]
        data["accounts"] = accs
        try:
            st = POOL_PATH.stat()
            _POOL_CACHE = ((str(POOL_PATH), st.st_mtime_ns, st.st_size, today), json.dumps(data, ensure_ascii=False))
        except OSError:
            _POOL_CACHE = None
        return data


def save_pool_raw(data: dict[str, Any]) -> None:
    global _POOL_CACHE
    with _LOCK:
        data["updatedAt"] = iso_now()
        _atomic_write(POOL_PATH, data)
        try:
            st = POOL_PATH.stat()
            _POOL_CACHE = ((str(POOL_PATH), st.st_mtime_ns, st.st_size, today_key()), json.dumps(data, ensure_ascii=False))
        except OSError:
            _POOL_CACHE = None


def format_tokens_zh(tokens: int | float) -> str:
    """Format a token count into compact, intuitive Chinese units (e.g. 5,670万 / 417万 / 1.2亿 / 2.5万 / 8.5K)."""
    n = max(0.0, float(tokens or 0.0))
    if n >= 100_000_000:
        val = n / 100_000_000.0
        txt = f"{val:.2f}".rstrip("0").rstrip(".")
        return f"{txt}亿"
    if n >= 100_000:
        return f"{int(round(n / 10_000.0)):,}万"
    if n >= 10_000:
        val = n / 10_000.0
        txt = f"{val:.1f}".rstrip("0").rstrip(".")
        return f"{txt}万"
    if n >= 1_000:
        val = n / 1_000.0
        txt = f"{val:.1f}".rstrip("0").rstrip(".")
        return f"{txt}K"
    return str(int(round(n)))


def _compute_avg_tokens_per_call(accounts: list[dict[str, Any]]) -> int:
    """Compute realistic average tokens/call from live pool telemetry (clamped 1,500–4,000, default 2,000)."""
    calls_today = sum(int(a.get("usedToday") or 0) for a in accounts)
    toks_today = sum(int(a.get("tokensToday") or 0) for a in accounts)
    if calls_today >= 20 and toks_today > 0:
        return max(1500, min(4000, int(round(toks_today / calls_today))))
    tot_ok = sum(int(a.get("totalSuccess") or 0) for a in accounts)
    tot_toks = sum(int(a.get("totalTokens") or 0) for a in accounts)
    if tot_ok >= 20 and tot_toks > 0:
        return max(1500, min(4000, int(round(tot_toks / tot_ok))))
    return 2000


def estimate_account_tokens(acc: dict[str, Any], avg_tokens_per_call: int = 2000) -> dict[str, Any]:
    """Estimate total & remaining free tokens for one account with transparent basis."""
    pid = str(acc.get("providerId") or "").strip().lower()
    daily_lim = max(0, int(acc.get("dailyLimit") or 0))
    used_today = max(0, int(acc.get("usedToday") or 0))
    rem_today = max(0, daily_lim - used_today)
    toks_today = max(0, int(acc.get("tokensToday") or 0))
    tot_toks = max(0, int(acc.get("totalTokens") or 0))
    n_models = max(1, len(acc.get("models") or []))
    bal = acc.get("balanceInfo") if isinstance(acc.get("balanceInfo"), dict) else {}
    bal_head = str(bal.get("headline") or "")
    avg_tpc = max(1500, min(4000, int(avg_tokens_per_call or 2000)))

    exact = False
    quota_mode = "calls"
    if pid in ("dashscope", "volcengine-ark", "tencent-tokenhub"):
        quota_mode = "tokens"
        per_model = 1_000_000 if pid == "dashscope" else 500_000
        unit_lbl = "100万" if pid == "dashscope" else "50万"
        grant_total = n_models * per_model
        if tot_toks < grant_total:
            est_daily = grant_total
            est_rem = max(0, grant_total - tot_toks)
            basis = f"官方送 {unit_lbl}/模型 × {n_models} 模型（已扣本机记录）"
            exact = True
        else:
            est_daily = daily_lim * avg_tpc
            est_rem = rem_today * avg_tpc
            basis = f"单模型 {unit_lbl} 赠额 · 今日按均耗 {avg_tpc / 1000:.1f}K/次折算"
    elif pid == "vaaya":
        quota_mode = "tokens"
        est_daily = 200_000
        est_rem = max(0, est_daily - toks_today) if toks_today > 0 else int(round(est_daily * (rem_today / max(1, daily_lim))))
        basis = "官方每日 20万 Token 免费额"
        exact = True
    elif pid == "longcat":
        quota_mode = "tokens"
        est_daily = 500_000
        est_rem = max(0, est_daily - toks_today) if toks_today < est_daily else rem_today * avg_tpc
        basis = "美团实名免费日额约 50万 Tok（已扣今日实耗）"
    elif pid == "cloudflare-workers-ai":
        quota_mode = "tokens"
        est_daily = 300_000
        est_rem = int(round(est_daily * (rem_today / max(1, daily_lim))))
        basis = "每日 10K Neurons ≈ 30万 Tok"
    elif pid == "supertoken":
        quota_mode = "tokens"
        est_daily = 200_000_000
        est_rem = max(0, est_daily - toks_today)
        basis = "官方每日 2亿 Token 免费池"
        exact = True
    elif pid == "siliconflow":
        m_cny = re.search(r"[¥￥]\s*(\d+(?:\.\d+)?)", bal_head)
        if m_cny:
            quota_mode = "tokens"
            cny = float(m_cny.group(1))
            est_daily = int(round(cny * 500_000))
            est_rem = max(0, est_daily - toks_today)
            basis = f"¥{cny:g} 赠金按 ¥2/1M 折算（另含永久免费小模型）"
        else:
            est_daily = daily_lim * avg_tpc
            est_rem = rem_today * avg_tpc
            basis = f"按本机均耗 {avg_tpc / 1000:.1f}K Tok/次参考折算"
    else:
        est_daily = daily_lim * avg_tpc
        est_rem = rem_today * avg_tpc
        basis = f"按次/限速通道 · 按本机均耗 {avg_tpc / 1000:.1f}K Tok/次参考折算"

    prefix = "" if exact else "≈ "
    return {
        "quotaMode": quota_mode,
        "estDailyTokens": int(est_daily),
        "estRemainingTokens": int(est_rem),
        "estDailyTokensLabel": f"{prefix}{format_tokens_zh(est_daily)} Tok",
        "estRemainingTokensLabel": f"{prefix}{format_tokens_zh(est_rem)} Tok",
        "tokenBasis": basis,
        "tokenExact": exact,
    }


def estimate_tokens_from_text(text: str, *, category: str = "api") -> dict[str, Any]:
    """Parse explicit tokens / USD / CNY credits / request counts from free-offer copy into an intuitive token estimate."""
    raw = str(text or "")
    if not raw:
        return {"estTokens": 0, "estTokensLabel": "", "estTokensBasis": ""}

    # 1. Explicit token amounts (CN or EN): e.g. 100万 token, 2亿 token, 500K tokens, 2M tokens
    # Cap at 5亿 (500M) so historical stats like "1年消耗 978亿 token" are never misread as personal free quotas.
    m_cn_tok = re.search(r"(\d+(?:\.\d+)?)\s*(亿|百万|千万|万)\s*(?:免费\s*)?(?:tokens?|tok\b|字)", raw, re.IGNORECASE)
    if m_cn_tok:
        val = float(m_cn_tok.group(1))
        unit = m_cn_tok.group(2)
        mult = {"亿": 1e8, "千万": 1e7, "百万": 1e6, "万": 1e4}[unit]
        toks = int(round(val * mult))
        if 10_000 <= toks <= 500_000_000:
            return {"estTokens": toks, "estTokensLabel": f"{format_tokens_zh(toks)} Tok", "estTokensBasis": "原文直标 Token 额度"}

    m_en_tok = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*([kmb])?\s*(?:free\s+)?(?:tokens?|tok)\b", raw, re.IGNORECASE)
    if m_en_tok:
        val = float(m_en_tok.group(1).replace(",", ""))
        u = (m_en_tok.group(2) or "").lower()
        mult = {"k": 1e3, "m": 1e6, "b": 1e9}.get(u, 1.0)
        toks = int(round(val * mult))
        if 10_000 <= toks <= 500_000_000:
            return {"estTokens": toks, "estTokensLabel": f"{format_tokens_zh(toks)} Tok", "estTokensBasis": "原文直标 Token 额度"}

    has_grant_ctx = bool(re.search(r"(?:free|credit|bonus|grant|trial|quota|赠|免费|白嫖|体验金|代金券|额度|抵扣|送\s*\$|送\s*[¥￥]|\$\s*\d+[^,，。\n]{0,12}(?:免费|额度|credit|bonus|free|trial))", raw, re.IGNORECASE))

    # 2. Explicit USD credits: e.g. $5 free credits, $1,250 额度 (blended $2 / 1M Tok -> $1 ≈ 50万 Tok)
    for m_usd in re.finditer(r"(?:\$\s*(\d+(?:,\d{3})*(?:\.\d+)?)|(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:usd|美金|美元))", raw, re.IGNORECASE):
        tail = raw[m_usd.end(): m_usd.end() + 14]
        if re.match(r"\s*(?:/\s*(?:mo|month|yr|year|m|月|年)|per\s+month|月付|年付)", tail, re.IGNORECASE):
            continue
        usd = float((m_usd.group(1) or m_usd.group(2) or "0").replace(",", ""))
        if has_grant_ctx and 0.5 <= usd <= 2000:
            toks = int(round(usd * 500_000))
            return {"estTokens": toks, "estTokensLabel": f"≈ {format_tokens_zh(toks)} Tok", "estTokensBasis": f"${usd:g} 额度按 $2/1M 折算"}

    # 3. Explicit CNY credits: e.g. 赠 ¥16, 送 20元体验金 (reject retail/VPS prices like ¥35/月, 原价¥48)
    for m_cny in re.finditer(r"(?:[¥￥]\s*(\d+(?:,\d{3})*(?:\.\d+)?)|(\d+(?:,\d{3})*(?:\.\d+)?)\s*元(?:\s*(?:体验金|代金券|赠金|额度|余额)))", raw, re.IGNORECASE):
        head = raw[max(0, m_cny.start() - 12): m_cny.start()]
        tail = raw[m_cny.end(): m_cny.end() + 14]
        if re.search(r"(?:原价|售价|买断|价格|收费|拼车|发车|月付|季付|年付)", head + tail):
            continue
        if re.match(r"\s*(?:/\s*(?:月|年|季)|一?个月)", tail):
            continue
        cny = float((m_cny.group(1) or m_cny.group(2) or "0").replace(",", ""))
        if has_grant_ctx and 1.0 <= cny <= 500:
            toks = int(round(cny * 500_000))
            return {"estTokens": toks, "estTokensLabel": f"≈ {format_tokens_zh(toks)} Tok", "estTokensBasis": f"¥{cny:g} 按 ¥2/1M 折算"}

    # 4. Explicit request / credit / completion counts (editors: ~15K Tok/req; API: ~2K Tok/req)
    m_req = re.search(
        r"(\d+(?:,\d{3})*)\s*(?:次(?:\s*/\s*(?:天|日|月))?|(?:free|fast|premium|bonus)?\s*(?:requests?|rpd|credits?|completions?|calls?))",
        raw,
        re.IGNORECASE,
    )
    if m_req:
        cnt = int(m_req.group(1).replace(",", ""))
        if 10 <= cnt <= 200_000:
            per_req = 15_000 if category == "editor" else 2_000
            toks = cnt * per_req
            note = f"{cnt:,} 次按编码均耗 {per_req // 1000}K/次估算" if category == "editor" else f"{cnt:,} 次按均耗 {per_req // 1000}K/次估算"
            return {"estTokens": toks, "estTokensLabel": f"≈ {format_tokens_zh(toks)} Tok", "estTokensBasis": note}

    return {"estTokens": 0, "estTokensLabel": "", "estTokensBasis": ""}


def sanitize_account_for_ui(acc: dict[str, Any], *, avg_tokens_per_call: int = 2000) -> dict[str, Any]:
    """Return UI-safe view of an account (NEVER includes plaintext apiKey)."""
    now_ts = time.time()
    cd_rem = max(0, int(float(acc.get("cooldownUntil") or 0.0) - now_ts))
    daily_lim = max(1, int(acc.get("dailyLimit") or 1))
    used = int(acc.get("usedToday") or 0)
    rem_pct = max(0, min(100, int(round((1.0 - used / daily_lim) * 100))))
    eff_status = (
        "cooldown"
        if cd_rem > 0
        else ("untested" if acc.get("lastStatus") == "cooldown" else (acc.get("lastStatus") or "untested"))
    )
    out = {k: v for k, v in acc.items() if k != "apiKey"}
    out["hasKey"] = bool(acc.get("apiKey"))
    out["maskedKey"] = mask_secret(acc.get("apiKey") or "")
    out["cooldownRemainingSec"] = cd_rem
    out["nextPatrolRemainingSec"] = max(0, int(float(acc.get("nextPatrolAt") or 0.0) - now_ts))
    out["effectiveStatus"] = eff_status
    out["remainingToday"] = max(0, daily_lim - used)
    out["remainingPct"] = (
        int(acc["balanceInfo"]["remainingPct"])
        if isinstance(acc.get("balanceInfo"), dict) and acc["balanceInfo"].get("remainingPct") is not None
        else rem_pct
    )
    out["successRatePct"] = (
        round((int(acc.get("totalSuccess") or 0) / int(acc.get("totalCalls") or 1)) * 100, 1)
        if int(acc.get("totalCalls") or 0) > 0
        else None
    )
    out["billing"] = get_provider_billing(acc.get("providerId") or "")
    out["quotaResetTier"] = get_quota_reset_tier(acc.get("providerId") or "")
    avail_models = get_available_models(acc, now_ts=now_ts)
    out["activeModelCount"] = len(avail_models)
    out["exhaustedModelsCount"] = len([k for k, v in (acc.get("exhaustedModels") or {}).items() if float(v or 0.0) > now_ts])
    s_cfg = load_settings()
    b_pats = s_cfg.get("blockedModelPatterns") or []
    q_default = model_quality.classify_model(
        acc.get("defaultModel") or "",
        provider_id=acc.get("providerId") or "",
        blocked_patterns=b_pats,
    )
    out["qualityTier"] = q_default["tier"]
    out["qualityScore"] = q_default["score"]
    out["qualityReason"] = q_default["reason"]
    out["qualityBlocked"] = q_default["blocked"]
    out["modelsWithQuality"] = [
        {"id": m, **model_quality.classify_model(m, provider_id=acc.get("providerId") or "", blocked_patterns=b_pats)}
        for m in (acc.get("models") or [])
    ]
    out.update(estimate_account_tokens(acc, avg_tokens_per_call=avg_tokens_per_call))
    return out


def get_budget_status() -> dict[str, Any]:
    """Return today's paid-fallback spend/calls vs configured daily guard caps."""
    with _LOCK:
        settings = load_settings()
        data = load_pool_raw()
        today = today_key()
        bs = data.get("budgetState") if isinstance(data.get("budgetState"), dict) else {}
        if bs.get("day") != today:
            spent_cny = 0.0
            paid_calls = 0
        else:
            spent_cny = round(float(bs.get("spentCny") or 0.0), 4)
            paid_calls = int(bs.get("paidCalls") or 0)
        cap_cny = float(settings.get("dailyPaidBudgetCny") or 5.0)
        cap_calls = int(settings.get("dailyPaidCallsLimit") or 200)
        within_guard = spent_cny < cap_cny and paid_calls < cap_calls
        return {
            "day": today,
            "paidFallbackEnabled": bool(settings.get("paidFallbackEnabled", False)),
            "spentCnyToday": round(spent_cny, 3),
            "dailyBudgetCny": round(cap_cny, 2),
            "remainingBudgetCny": round(max(0.0, cap_cny - spent_cny), 3),
            "paidCallsToday": paid_calls,
            "dailyPaidCallsLimit": cap_calls,
            "withinGuard": within_guard,
        }


def record_paid_spend(tokens: int, est_cny_per_1m: float) -> float:
    """Record estimated paid-fallback spend for today and return est_cost_cny."""
    est_cost = round(max(0.0001, (max(1, int(tokens)) / 1_000_000.0) * max(0.1, float(est_cny_per_1m or 2.0))), 5)
    with _LOCK:
        data = load_pool_raw()
        today = today_key()
        bs = data.get("budgetState") if isinstance(data.get("budgetState"), dict) else {}
        if bs.get("day") != today:
            bs = {"day": today, "spentCny": 0.0, "paidCalls": 0}
        bs["spentCny"] = round(float(bs.get("spentCny") or 0.0) + est_cost, 5)
        bs["paidCalls"] = int(bs.get("paidCalls") or 0) + 1
        data["budgetState"] = bs
        save_pool_raw(data)
    return est_cost


def list_accounts_ui() -> list[dict[str, Any]]:
    data = load_pool_raw()
    accs = data["accounts"]
    avg_tpc = _compute_avg_tokens_per_call(accs)
    return [sanitize_account_for_ui(a, avg_tokens_per_call=avg_tpc) for a in accs]


def get_account_secret(account_id: str) -> dict[str, Any] | None:
    data = load_pool_raw()
    for a in data["accounts"]:
        if a["id"] == account_id:
            return a
    return None


def auto_import_local_keys(*, initial_boot: bool = False) -> dict[str, Any]:
    """Safely import matching free-tier provider keys from local .env files and optional TOKENSPRING_KEYS_JSON."""
    with _LOCK:
        data = _read_json(POOL_PATH, {"schemaVersion": 1, "updatedAt": iso_now(), "accounts": []})
        accounts = [_normalize_account(a) for a in (data.get("accounts") or []) if isinstance(a, dict)]
        existing_fps = {_key_fingerprint(a["providerId"], a["apiKey"]) for a in accounts if a.get("apiKey")}
        env_map = read_local_env_secrets()

        imported: list[str] = []
        skipped: list[str] = []

        # Order presets by best free-tier value first
        for preset in PROVIDER_PRESETS:
            pid = preset["providerId"]
            for env_name in preset.get("localEnvKeys") or []:
                val = env_map.get(env_name, "").strip()
                if not val or _skip_placeholder(val):
                    continue
                fp = _key_fingerprint(pid, val)
                if fp in existing_fps:
                    skipped.append(f"{preset['name']} ({env_name})")
                    break
                # Never auto-import paid-only providers (deepseek / moonshot) into the free pool automatically
                if preset.get("freeTier") is False:
                    continue
                if initial_boot and pid not in ("openrouter", "gemini", "zhipu", "modelscope", "nvidia-nim", "groq", "siliconflow", "dashscope", "volcengine-ark", "tencent-tokenhub", "huggingface"):
                    continue
                same_prov = sum(1 for a in accounts if a["providerId"] == pid)
                acc_base = preset["baseUrl"]
                if pid == "tencent-tokenhub" and env_map.get("TOKENHUB_BASE_URL"):
                    acc_base = env_map["TOKENHUB_BASE_URL"].strip().rstrip("/")
                acc = _normalize_account(
                    {
                        "providerId": pid,
                        "alias": f"{preset['name']} · 本机 {env_name}" if same_prov > 0 else f"{preset['name']} · 本机主号",
                        "baseUrl": acc_base,
                        "apiKey": val,
                        "keySource": "local_env",
                        "keyEnvName": env_name,
                        "enabled": True,
                        "inPool": pid in ("openrouter", "gemini", "zhipu", "modelscope", "nvidia-nim", "groq", "siliconflow", "volcengine-ark", "tencent-tokenhub", "dashscope"),
                        "isActivePrimary": len(accounts) == 0,
                        "priority": 94 if pid in ("tencent-tokenhub", "zhipu", "dashscope", "volcengine-ark") else (90 if pid in ("openrouter", "gemini", "modelscope") else 80),
                        "tags": ["本机自动导入", preset["regionLabel"]],
                        "note": preset["quotaNote"],
                    }
                )
                accounts.append(acc)
                existing_fps.add(fp)
                imported.append(f"{preset['name']} ({env_name})")
                break

        data["accounts"] = accounts
        save_pool_raw(data)
        return {"ok": True, "imported": imported, "importedCount": len(imported), "skippedCount": len(skipped)}


def upsert_account(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        data = load_pool_raw()
        accounts = data["accounts"]
        aid = str(payload.get("id") or "").strip()
        existing = next((a for a in accounts if a["id"] == aid), None) if aid else None

        if existing:
            for field in (
                "alias",
                "baseUrl",
                "portalUrl",
                "defaultModel",
                "dailyLimit",
                "rpmLimit",
                "priority",
                "enabled",
                "inPool",
                "paidFallbackAllowed",
                "paidModel",
                "note",
                "tierBadge",
                "region",
                "regionLabel",
                "cnDirect",
                "noCard",
            ):
                if field in payload and payload[field] is not None:
                    existing[field] = payload[field]
            if payload.get("apiKey") and not str(payload["apiKey"]).startswith("••••"):
                existing["apiKey"] = str(payload["apiKey"]).strip()
            if isinstance(payload.get("models"), list):
                existing["models"] = [str(x).strip() for x in payload["models"] if str(x).strip()][:30]
            elif isinstance(payload.get("modelsText"), str):
                ms = [x.strip() for x in re.split(r"[\n,]+", payload["modelsText"]) if x.strip()]
                if ms:
                    existing["models"] = ms[:30]
            if isinstance(payload.get("tags"), list):
                existing["tags"] = [str(x).strip() for x in payload["tags"] if str(x).strip()][:8]
            elif isinstance(payload.get("tagsText"), str):
                existing["tags"] = [x.strip() for x in re.split(r"[,，\s]+", payload["tagsText"]) if x.strip()][:8]
            idx = accounts.index(existing)
            accounts[idx] = _normalize_account(existing)
            save_pool_raw(data)
            return {"ok": True, "account": sanitize_account_for_ui(accounts[idx]), "created": False}

        # Create new account
        pid = str(payload.get("providerId") or "custom").strip()
        preset = PRESET_BY_ID.get(pid) or PRESET_BY_ID["custom"]
        api_key = str(payload.get("apiKey") or "").strip()
        if not api_key:
            return {"ok": False, "error": "请填写 API Key"}
        models = payload.get("models")
        if isinstance(payload.get("modelsText"), str) and payload["modelsText"].strip():
            models = [x.strip() for x in re.split(r"[\n,]+", payload["modelsText"]) if x.strip()]
        tags = payload.get("tags")
        if isinstance(payload.get("tagsText"), str):
            tags = [x.strip() for x in re.split(r"[,，\s]+", payload["tagsText"]) if x.strip()]
        same_n = sum(1 for a in accounts if a["providerId"] == pid)
        alias = str(payload.get("alias") or "").strip() or f"{preset['name']} #{same_n + 1}"
        new_acc = _normalize_account(
            {
                "providerId": pid,
                "providerName": str(payload.get("providerName") or preset["name"]),
                "alias": alias,
                "baseUrl": str(payload.get("baseUrl") or preset["baseUrl"]),
                "portalUrl": str(payload.get("portalUrl") or preset.get("portalUrl") or ""),
                "apiKey": api_key,
                "keySource": str(payload.get("keySource") or "manual"),
                "defaultModel": str(payload.get("defaultModel") or preset["defaultModel"]),
                "models": models if isinstance(models, list) and models else list(preset["freeModels"]),
                "dailyLimit": int(payload.get("dailyLimit") or preset["dailyLimit"]),
                "rpmLimit": int(payload.get("rpmLimit") or preset["rpmLimit"]),
                "priority": int(payload.get("priority") or 80),
                "enabled": bool(payload.get("enabled", True)),
                "inPool": bool(payload.get("inPool", pid not in ("deepseek", "moonshot"))),
                "paidFallbackAllowed": bool(payload.get("paidFallbackAllowed", pid in ("deepseek", "moonshot"))),
                "paidModel": str(payload.get("paidModel") or get_provider_billing(pid).get("paidModel") or preset["defaultModel"]),
                "isActivePrimary": len(accounts) == 0,
                "tags": tags if isinstance(tags, list) else [preset["regionLabel"]],
                "note": str(payload.get("note") or preset["quotaNote"]),
                "region": str(payload.get("region") or preset["region"]),
                "regionLabel": str(payload.get("regionLabel") or preset["regionLabel"]),
                "cnDirect": bool(payload.get("cnDirect", preset["cnDirect"])),
                "noCard": bool(payload.get("noCard", preset["noCard"])),
                "tierBadge": str(payload.get("tierBadge") or preset["tierBadge"]),
                "planStyle": str(payload.get("planStyle") or preset["planStyle"]),
            }
        )
        accounts.append(new_acc)
        save_pool_raw(data)
        return {"ok": True, "account": sanitize_account_for_ui(new_acc), "created": True}


def batch_import_keys(payload: dict[str, Any]) -> dict[str, Any]:
    """Batch-add multiple keys for a provider (one key per line or `alias|key` or JSON array)."""
    pid = str(payload.get("providerId") or "openrouter").strip()
    preset = PRESET_BY_ID.get(pid) or PRESET_BY_ID["custom"]
    raw_text = str(payload.get("lines") or "").strip()
    if not raw_text:
        return {"ok": False, "error": "请粘贴至少一行 Key（支持每行一个 Key，或 备注|Key，或 JSON 数组）"}

    entries: list[dict[str, Any]] = []
    if raw_text.startswith("["):
        try:
            arr = json.loads(raw_text)
            if isinstance(arr, list):
                for idx, item in enumerate(arr, 1):
                    if isinstance(item, str) and item.strip():
                        entries.append({"apiKey": item.strip(), "alias": f"{preset['name']} 批量#{idx}"})
                    elif isinstance(item, dict) and item.get("apiKey"):
                        entries.append(item)
        except Exception as exc:
            return {"ok": False, "error": f"JSON 解析失败：{exc}"}
    else:
        for idx, line in enumerate(raw_text.splitlines(), 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "|" in s:
                alias_part, key_part = s.split("|", 1)
                entries.append({"alias": alias_part.strip() or f"{preset['name']} 批量#{idx}", "apiKey": key_part.strip()})
            elif "," in s and not s.startswith("sk-"):
                alias_part, key_part = s.split(",", 1)
                entries.append({"alias": alias_part.strip() or f"{preset['name']} 批量#{idx}", "apiKey": key_part.strip()})
            else:
                entries.append({"alias": f"{preset['name']} 批量#{idx}", "apiKey": s})

    if not entries:
        return {"ok": False, "error": "未解析到有效 Key"}

    with _LOCK:
        data = load_pool_raw()
        accounts = data["accounts"]
        existing_fps = {_key_fingerprint(a["providerId"], a["apiKey"]) for a in accounts if a.get("apiKey")}
        added = 0
        dupes = 0
        for ent in entries:
            ep = str(ent.get("providerId") or pid)
            pr = PRESET_BY_ID.get(ep) or preset
            k = str(ent.get("apiKey") or "").strip()
            if not k or _skip_placeholder(k):
                continue
            fp = _key_fingerprint(ep, k)
            if fp in existing_fps:
                dupes += 1
                continue
            acc = _normalize_account(
                {
                    "providerId": ep,
                    "alias": str(ent.get("alias") or f"{pr['name']} #{len(accounts) + 1}"),
                    "baseUrl": str(ent.get("baseUrl") or payload.get("baseUrl") or pr["baseUrl"]),
                    "apiKey": k,
                    "keySource": "batch_import",
                    "defaultModel": str(ent.get("defaultModel") or payload.get("defaultModel") or pr["defaultModel"]),
                    "dailyLimit": int(ent.get("dailyLimit") or payload.get("dailyLimit") or pr["dailyLimit"]),
                    "rpmLimit": int(ent.get("rpmLimit") or payload.get("rpmLimit") or pr["rpmLimit"]),
                    "priority": int(ent.get("priority") or 80),
                    "enabled": True,
                    "inPool": True,
                    "tags": ["批量导入", pr["regionLabel"]],
                    "note": str(ent.get("note") or pr["quotaNote"]),
                }
            )
            accounts.append(acc)
            existing_fps.add(fp)
            added += 1
        save_pool_raw(data)
    return {"ok": True, "added": added, "duplicatesSkipped": dupes, "totalAccounts": len(accounts)}


def delete_accounts(ids: list[str]) -> dict[str, Any]:
    id_set = {str(x).strip() for x in ids if str(x).strip()}
    if not id_set:
        return {"ok": False, "error": "未选择账号"}
    with _LOCK:
        data = load_pool_raw()
        before = len(data["accounts"])
        data["accounts"] = [a for a in data["accounts"] if a["id"] not in id_set]
        removed = before - len(data["accounts"])
        save_pool_raw(data)
    return {"ok": True, "removed": removed}


def batch_mutate_accounts(ids: list[str], action: str) -> dict[str, Any]:
    id_set = {str(x).strip() for x in ids if str(x).strip()}
    if not id_set:
        return {"ok": False, "error": "未选择账号"}
    with _LOCK:
        data = load_pool_raw()
        changed = 0
        for a in data["accounts"]:
            if a["id"] not in id_set:
                continue
            if action == "enable":
                a["enabled"] = True
                changed += 1
            elif action == "disable":
                a["enabled"] = False
                changed += 1
            elif action == "join_pool":
                a["inPool"] = True
                a["enabled"] = True
                changed += 1
            elif action == "leave_pool":
                a["inPool"] = False
                changed += 1
            elif action == "clear_cooldown":
                a["cooldownUntil"] = 0.0
                if a.get("lastStatus") == "cooldown":
                    a["lastStatus"] = "untested"
                changed += 1
            elif action == "reset_today":
                a["usedToday"] = 0
                a["tokensToday"] = 0
                a["errorsToday"] = 0
                a["cooldownUntil"] = 0.0
                changed += 1
            elif action == "set_primary":
                for other in data["accounts"]:
                    other["isActivePrimary"] = other["id"] == a["id"]
                a["enabled"] = True
                a["inPool"] = True
                changed = 1
                break
        save_pool_raw(data)
    return {"ok": True, "changed": changed, "action": action}


def record_account_call_outcome(
    account_id: str,
    *,
    ok: bool,
    status_code: int,
    latency_ms: int,
    tokens: int = 0,
    error: str = "",
    cooldown_sec: int = 0,
    is_probe: bool = False,
    rate_limit_remaining: int | None = None,
    rate_limit_reset_at: float | None = None,
) -> None:
    with _LOCK:
        data = load_pool_raw()
        today = today_key()
        for a in data["accounts"]:
            if a["id"] != account_id:
                continue
            if a.get("usageDay") != today:
                a["usageDay"] = today
                a["usedToday"] = 0
                a["tokensToday"] = 0
                a["errorsToday"] = 0
            now_iso = iso_now()
            a["lastLatencyMs"] = int(latency_ms)
            if ok and latency_ms > 0:
                prev_ewma = int(a.get("ewmaLatencyMs") or 0)
                if prev_ewma <= 0:
                    a["ewmaLatencyMs"] = min(int(latency_ms), 20000)
                elif latency_ms < prev_ewma:
                    # Recover quickly once provider responds fast again
                    a["ewmaLatencyMs"] = int(round(prev_ewma * 0.5 + latency_ms * 0.5))
                else:
                    # Dampen outlier long-generation wall times so one 40s response doesn't poison fast tier
                    capped = min(int(latency_ms), 20000)
                    a["ewmaLatencyMs"] = int(round(prev_ewma * 0.75 + capped * 0.25))
            if rate_limit_remaining is not None:
                a["rateLimitRemainingReq"] = int(rate_limit_remaining)
            if rate_limit_reset_at is not None:
                a["rateLimitResetAt"] = float(rate_limit_reset_at)
            if is_probe:
                a["lastTestedAt"] = now_iso
            else:
                a["lastUsedAt"] = now_iso
                a["totalCalls"] = int(a.get("totalCalls") or 0) + 1
                a["usedToday"] = int(a.get("usedToday") or 0) + 1
                if tokens > 0:
                    a["tokensToday"] = int(a.get("tokensToday") or 0) + int(tokens)
                    a["totalTokens"] = int(a.get("totalTokens") or 0) + int(tokens)
            if ok:
                if not is_probe:
                    a["totalSuccess"] = int(a.get("totalSuccess") or 0) + 1
                a["lastStatus"] = "healthy"
                a["lastError"] = ""
                a["lastErrorCode"] = 0
                a["consecutiveFailures"] = 0
                a["nextPatrolAt"] = 0.0
                a["cooldownUntil"] = 0.0
                # If upstream explicitly reported 0 remaining requests with a reset timestamp, apply gentle pre-emptive cooldown
                if rate_limit_remaining == 0 and rate_limit_reset_at and rate_limit_reset_at > time.time():
                    a["cooldownUntil"] = min(time.time() + 180.0, float(rate_limit_reset_at))
                    a["lastStatus"] = "cooldown"
            else:
                if not is_probe:
                    a["errorsToday"] = int(a.get("errorsToday") or 0) + 1
                a["lastError"] = str(error or f"HTTP {status_code}")[:240]
                a["lastErrorCode"] = int(status_code or 0)
                a["consecutiveFailures"] = int(a.get("consecutiveFailures") or 0) + 1
                if cooldown_sec > 0:
                    a["cooldownUntil"] = time.time() + cooldown_sec
                    a["lastStatus"] = "cooldown"
                else:
                    a["lastStatus"] = "error"
            break
        save_pool_raw(data)


def append_request_log(entry: dict[str, Any]) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with LOGS_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def read_request_logs(limit: int = 120) -> list[dict[str, Any]]:
    if not LOGS_PATH.is_file():
        return []
    try:
        lines = LOGS_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        out = []
        for l in reversed(lines[-limit:]):
            l = l.strip()
            if not l:
                continue
            try:
                out.append(json.loads(l))
            except Exception:
                continue
        return out
    except Exception:
        return []


def _is_account_live_free(a: dict[str, Any]) -> bool:
    if not a.get("enabled"):
        return False
    bal = a.get("balanceInfo") if isinstance(a.get("balanceInfo"), dict) else {}
    if bal.get("checked"):
        return bool(bal.get("isFreeAvailable"))
    return str(a.get("effectiveStatus") or "") in ("healthy", "untested")


def compute_pool_summary() -> dict[str, Any]:
    accs = list_accounts_ui()
    total = len(accs)
    enabled = sum(1 for a in accs if a["enabled"])
    in_pool = sum(1 for a in accs if a["enabled"] and a["inPool"])
    healthy = sum(1 for a in accs if a["enabled"] and a["effectiveStatus"] == "healthy")
    cooldown = sum(1 for a in accs if a["enabled"] and a["effectiveStatus"] == "cooldown")
    err_cnt = sum(1 for a in accs if a["enabled"] and a["effectiveStatus"] == "error")
    calls_today = sum(int(a.get("usedToday") or 0) for a in accs)
    tokens_today = sum(int(a.get("tokensToday") or 0) for a in accs)
    daily_capacity = sum(int(a.get("dailyLimit") or 0) for a in accs if a["enabled"] and a["inPool"])
    remaining_capacity = sum(int(a.get("remainingToday") or 0) for a in accs if a["enabled"] and a["inPool"])
    live_free = [a for a in accs if _is_account_live_free(a)]
    tok_live = [a for a in live_free if a.get("quotaMode") == "tokens"]
    call_live = [a for a in live_free if a.get("quotaMode") != "tokens"]
    tok_pool_daily = sum(int(a.get("estDailyTokens") or 0) for a in tok_live)
    tok_pool_rem = sum(int(a.get("estRemainingTokens") or 0) for a in tok_live)
    call_pool_daily = sum(int(a.get("dailyLimit") or 0) for a in call_live)
    call_pool_rem = sum(int(a.get("remainingToday") or 0) for a in call_live)
    call_pool_est_rem_tok = sum(int(a.get("estRemainingTokens") or 0) for a in call_live)
    est_daily_tokens = sum(int(a.get("estDailyTokens") or 0) for a in live_free)
    est_remaining_tokens = sum(int(a.get("estRemainingTokens") or 0) for a in live_free)
    avg_tpc = _compute_avg_tokens_per_call(accs)
    providers_covered = len({a["providerId"] for a in accs if a["enabled"]})
    agent_cnt = 0
    agent_toks = 0
    agent_monthly_calls = 0
    try:
        import agent_quotas as _aq
        ag_sum = _aq.get_agent_pool_summary()
        agent_cnt = int(ag_sum.get("enabledCount") or 0)
        agent_toks = int(ag_sum.get("agentPoolTokens") or 0)
        agent_monthly_calls = int(ag_sum.get("agentMonthlyCalls") or 0)
    except Exception:
        pass
    combined_tok_rem = tok_pool_rem + agent_toks
    return {
        "totalAccounts": total,
        "enabledAccounts": enabled,
        "inPoolAccounts": in_pool,
        "healthyAccounts": healthy,
        "cooldownAccounts": cooldown,
        "errorAccounts": err_cnt,
        "providersCovered": providers_covered,
        "callsToday": calls_today,
        "tokensToday": tokens_today,
        "dailyCapacity": daily_capacity,
        "remainingCapacity": remaining_capacity,
        "remainingPct": round((remaining_capacity / daily_capacity) * 100, 1) if daily_capacity > 0 else 0.0,
        "avgTokensPerCall": avg_tpc,
        "tokenPoolCount": len(tok_live),
        "tokenPoolDaily": tok_pool_daily,
        "tokenPoolRemaining": tok_pool_rem,
        "tokenPoolDailyLabel": f"≈ {format_tokens_zh(tok_pool_daily)} Tok" if tok_pool_daily > 0 else "0 Tok",
        "tokenPoolRemainingLabel": f"≈ {format_tokens_zh(tok_pool_rem)} Tok" if tok_pool_rem > 0 else "0 Tok",
        "agentPoolCount": agent_cnt,
        "agentPoolTokens": agent_toks,
        "agentPoolTokensLabel": f"≈ {format_tokens_zh(agent_toks)} Tok" if agent_toks > 0 else "0 Tok",
        "agentMonthlyCalls": agent_monthly_calls,
        "combinedTokenRemaining": combined_tok_rem,
        "combinedTokenRemainingLabel": f"≈ {format_tokens_zh(combined_tok_rem)} Tok" if combined_tok_rem > 0 else "0 Tok",
        "combinedTokenShortLabel": format_tokens_zh(combined_tok_rem) if combined_tok_rem > 0 else "0",
        "callPoolCount": len(call_live),
        "callPoolDaily": call_pool_daily,
        "callPoolRemaining": call_pool_rem,
        "callPoolEstRemainingTokens": call_pool_est_rem_tok,
        "callPoolEstRemainingTokensLabel": f"≈ {format_tokens_zh(call_pool_est_rem_tok)} Tok" if call_pool_est_rem_tok > 0 else "0 Tok",
        "estDailyTokens": est_daily_tokens,
        "estRemainingTokens": est_remaining_tokens,
        "estDailyTokensLabel": f"≈ {format_tokens_zh(est_daily_tokens)} Tok",
        "estRemainingTokensLabel": f"≈ {format_tokens_zh(est_remaining_tokens)} Tok",
    }


def _svg_escape(text: Any) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def compute_savings_card(*, reference_usd_per_1m: float = 3.0, usd_to_cny: float = 7.2) -> dict[str, Any]:
    """Compute shareable zero-cost AI savings & pool utilization metrics for social cards."""
    summary = compute_pool_summary()
    accs = list_accounts_ui()
    budget = get_budget_status()

    total_calls = sum(int(a.get("totalCalls") or 0) for a in accs)
    total_success = sum(int(a.get("totalSuccess") or 0) for a in accs)
    total_tokens = sum(int(a.get("totalTokens") or 0) for a in accs)
    calls_today = int(summary.get("callsToday") or 0)
    tokens_today = int(summary.get("tokensToday") or 0)

    # Estimate tokens conservatively when older logs/providers omitted token usage
    eff_total_tokens = max(total_tokens, total_success * 1200)
    eff_today_tokens = max(tokens_today, calls_today * 1200)
    est_saved_usd = round((eff_total_tokens / 1_000_000.0) * reference_usd_per_1m, 2)
    est_saved_cny = round(est_saved_usd * usd_to_cny, 2)
    today_saved_usd = round((eff_today_tokens / 1_000_000.0) * reference_usd_per_1m, 2)
    today_saved_cny = round(today_saved_usd * usd_to_cny, 2)

    success_rate = round((total_success / total_calls) * 100.0, 1) if total_calls > 0 else 100.0
    top_providers = sorted(
        [
            {
                "providerId": a.get("providerId") or "",
                "name": a.get("providerName") or a.get("alias") or a.get("providerId") or "",
                "totalCalls": int(a.get("totalCalls") or 0),
                "totalTokens": int(a.get("totalTokens") or 0),
                "defaultModel": a.get("defaultModel") or "",
                "qualityTier": a.get("qualityTier") or "A",
            }
            for a in accs
            if a.get("enabled")
        ],
        key=lambda x: (-x["totalCalls"], -x["totalTokens"], x["name"]),
    )[:4]

    tok_m = eff_total_tokens / 1_000_000.0
    tok_label = f"{tok_m:.2f}M" if tok_m >= 1.0 else (f"{eff_total_tokens / 1000.0:.1f}K" if eff_total_tokens >= 1000 else str(eff_total_tokens))
    spent_cny = float(budget.get("spentCnyToday") or 0.0)
    share_zh = (
        f"用开源本地网关 算力泉 TokenSpring 把 {summary['providersCovered']} 家免费大模型聚成一个本地接口：\n"
        f"累计白嫖 {total_calls:,} 次调用 / {tok_label} Tokens（今日 {calls_today:,} 次），"
        f"折合省下约 ¥{est_saved_cny:.2f}（${est_saved_usd:.2f}），真实付费 ¥{spent_cny:.2f}！\n"
        f"支持 OpenAI + Anthropic + MCP，Claude Code / Cursor 直接零成本跑：https://github.com/diankourenxia/tokenspring"
    )
    share_en = (
        f"Pooled {summary['providersCovered']} free LLM providers locally with open-source TokenSpring: "
        f"{total_calls:,} calls / {tok_label} tokens routed (~${est_saved_usd:.2f} saved, $0 spent on auto:free). "
        f"OpenAI + Anthropic + MCP compatible: https://github.com/diankourenxia/tokenspring"
    )
    return {
        "ok": True,
        "generatedAt": iso_now(),
        "day": today_key(),
        "totalCalls": total_calls,
        "totalSuccess": total_success,
        "successRatePct": success_rate,
        "totalTokens": eff_total_tokens,
        "reportedTokens": total_tokens,
        "tokensLabel": tok_label,
        "callsToday": calls_today,
        "tokensToday": eff_today_tokens,
        "activeFreeChannels": int(summary.get("inPoolAccounts") or 0),
        "healthyChannels": int(summary.get("healthyAccounts") or 0),
        "providersCovered": int(summary.get("providersCovered") or 0),
        "remainingCapacityToday": int(summary.get("remainingCapacity") or 0),
        "paidSpentCnyToday": spent_cny,
        "estimatedSavedUsd": est_saved_usd,
        "estimatedSavedCny": est_saved_cny,
        "todaySavedUsd": today_saved_usd,
        "todaySavedCny": today_saved_cny,
        "referenceRateUsdPer1M": reference_usd_per_1m,
        "topProviders": top_providers,
        "shareTextZh": share_zh,
        "shareTextEn": share_en,
    }


def render_savings_card_svg(stats: dict[str, Any] | None = None) -> str:
    """Render a self-contained 1200x630 social-ready SVG trophy card (X / Xiaohongshu / GitHub)."""
    st = stats or compute_savings_card()
    saved_usd = f"${float(st.get('estimatedSavedUsd') or 0.0):,.2f}"
    saved_cny = f"≈ ¥{float(st.get('estimatedSavedCny') or 0.0):,.2f}"
    tok_label = _svg_escape(st.get("tokensLabel") or "0")
    total_calls = f"{int(st.get('totalCalls') or 0):,}"
    calls_today = f"{int(st.get('callsToday') or 0):,}"
    channels = str(int(st.get("activeFreeChannels") or 0))
    providers = str(int(st.get("providersCovered") or 0))
    rem_today = f"{int(st.get('remainingCapacityToday') or 0):,}"
    sr = f"{float(st.get('successRatePct') or 100.0):.1f}%"
    day = _svg_escape(st.get("day") or today_key())

    chips_svg: list[str] = []
    top = st.get("topProviders") or []
    for idx, p in enumerate(top[:4]):
        cx = 72 + idx * 268
        pname = _svg_escape(str(p.get("name") or p.get("providerId") or "")[:18])
        pmodel = _svg_escape(str(p.get("defaultModel") or "")[:24])
        pcalls = f"{int(p.get('totalCalls') or 0):,} 次"
        tier = _svg_escape(str(p.get("qualityTier") or "A"))
        is_s = tier.upper() == "S"
        badge_bg = "#2A2312" if is_s else "#14261B"
        badge_fg = "#FFD978" if is_s else "#4ADE80"
        badge_bd = "#5A4720" if is_s else "#235334"
        chips_svg.append(
            f'<g transform="translate({cx}, 430)">'
            f'<rect width="252" height="92" rx="14" fill="#0E0E14" stroke="#23232D" stroke-width="1.2"/>'
            f'<rect x="196" y="14" width="42" height="22" rx="11" fill="{badge_bg}" stroke="{badge_bd}" stroke-width="1"/>'
            f'<text x="217" y="29" text-anchor="middle" fill="{badge_fg}" font-size="12" font-weight="700" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">{tier} 级</text>'
            f'<text x="16" y="31" fill="#FFFFFF" font-size="16" font-weight="700" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">{pname}</text>'
            f'<text x="16" y="55" fill="#8A8F9E" font-size="12.5" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">{pmodel}</text>'
            f'<text x="16" y="77" fill="#FFD978" font-size="13" font-weight="600" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">{_svg_escape(pcalls)}</text>'
            f"</g>"
        )
    chips_block = "".join(chips_svg)

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#050507"/>
      <stop offset="55%" stop-color="#09090D"/>
      <stop offset="100%" stop-color="#0E0E14"/>
    </linearGradient>
    <linearGradient id="gold" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#FFF0C2"/>
      <stop offset="45%" stop-color="#FFD978"/>
      <stop offset="100%" stop-color="#E5AF43"/>
    </linearGradient>
    <radialGradient id="aurora1" cx="78%" cy="10%" r="52%">
      <stop offset="0%" stop-color="#FFD978" stop-opacity="0.16"/>
      <stop offset="100%" stop-color="#FFD978" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="aurora2" cx="22%" cy="88%" r="44%">
      <stop offset="0%" stop-color="#E5AF43" stop-opacity="0.08"/>
      <stop offset="100%" stop-color="#E5AF43" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="1200" height="630" rx="28" fill="url(#bg)"/>
  <rect width="1200" height="630" rx="28" fill="url(#aurora1)"/>
  <rect width="1200" height="630" rx="28" fill="url(#aurora2)"/>
  <rect x="24" y="24" width="1152" height="582" rx="22" fill="none" stroke="#262632" stroke-width="1.4"/>
  <line x1="88" y1="24" x2="460" y2="24" stroke="url(#gold)" stroke-opacity="0.65" stroke-width="2"/>

  <g transform="translate(72, 66)">
    <rect width="46" height="46" rx="13" fill="#12121A" stroke="#FFD978" stroke-opacity="0.48" stroke-width="1.4"/>
    <circle cx="23" cy="30" r="11" fill="none" stroke="#FFD978" stroke-opacity="0.35" stroke-width="1.8"/>
    <path d="M23 10c3.6 5.2 6.4 9.4 6.4 13a6.4 6.4 0 1 1-12.8 0c0-3.6 2.8-7.8 6.4-13z" fill="url(#gold)"/>
    <circle cx="23" cy="23.5" r="2.2" fill="#09090D"/>
    <text x="64" y="24" fill="#FFFFFF" font-size="24" font-weight="800" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">算力泉 TokenSpring</text>
    <text x="64" y="45" fill="#8A8F9E" font-size="14" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">WodeApp Ecosystem · OpenAI + Anthropic + MCP · Zero-Cost Pooling</text>
  </g>

  <g transform="translate(888, 68)">
    <rect width="240" height="40" rx="20" fill="#12121A" stroke="#FFD978" stroke-opacity="0.36"/>
    <circle cx="24" cy="20" r="4.5" fill="#4ADE80"/>
    <text x="130" y="25" text-anchor="middle" fill="#FFD978" font-size="13.5" font-weight="700" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">LIVE REPORT · {day}</text>
  </g>

  <text x="72" y="182" fill="#8A8F9E" font-size="17" font-weight="600" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">累计节省商用 API 费用（按 $3 / 1M Tokens 估算）</text>
  <text x="72" y="266" fill="url(#gold)" font-size="78" font-weight="800" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">{_svg_escape(saved_usd)}</text>
  <text x="415" y="262" fill="#D4D7E1" font-size="28" font-weight="700" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">{_svg_escape(saved_cny)}</text>
  <text x="72" y="302" fill="#D4D7E1" font-size="16" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">auto:free 纯免费保护 · <tspan fill="#4ADE80" font-weight="700">实花 ¥0</tspan> · 成功率 {sr} · 今日剩余免费额度 {rem_today} 次</text>

  <g transform="translate(72, 332)">
    <rect width="252" height="74" rx="14" fill="#0C0C10" stroke="#23232D"/>
    <text x="18" y="28" fill="#8A8F9E" font-size="13" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">累计免费 Tokens</text>
    <text x="18" y="58" fill="#FFFFFF" font-size="28" font-weight="800" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">{tok_label}</text>
  </g>
  <g transform="translate(340, 332)">
    <rect width="252" height="74" rx="14" fill="#0C0C10" stroke="#23232D"/>
    <text x="18" y="28" fill="#8A8F9E" font-size="13" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">累计 / 今日调用</text>
    <text x="18" y="58" fill="#FFFFFF" font-size="26" font-weight="800" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">{total_calls} / {calls_today}</text>
  </g>
  <g transform="translate(608, 332)">
    <rect width="252" height="74" rx="14" fill="#0C0C10" stroke="#23232D"/>
    <text x="18" y="28" fill="#8A8F9E" font-size="13" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">聚合免费通道 / 平台</text>
    <text x="18" y="58" fill="#FFFFFF" font-size="26" font-weight="800" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">{channels} 通道 · {providers} 家</text>
  </g>
  <g transform="translate(876, 332)">
    <rect width="252" height="74" rx="14" fill="#0C0C10" stroke="#23232D"/>
    <text x="18" y="28" fill="#8A8F9E" font-size="13" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">本地网关端点</text>
    <text x="18" y="57" fill="#FFD978" font-size="20" font-weight="700" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">127.0.0.1:8789/v1</text>
  </g>

  {chips_block}

  <line x1="72" y1="548" x2="1128" y2="548" stroke="#23232D"/>
  <text x="72" y="579" fill="#8A8F9E" font-size="15" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">github.com/diankourenxia/tokenspring</text>
  <text x="1128" y="579" text-anchor="end" fill="#FFD978" font-size="15" font-weight="600" font-family="ui-sans-serif,system-ui,-apple-system,sans-serif">在线免费模型全景图鉴 · tokenspring.wodeapp.cn</text>
</svg>'''


def _describe_model_for_humans(model_id: str, provider_id: str = "", tier: str = "A") -> dict[str, Any]:
    """Classify a model into a colorful visual family, human-friendly short name, and capability tags."""
    raw = str(model_id or "").strip()
    low = raw.lower()
    # Short human-readable name (strip org prefix like nvidia/, @cf/openai/, deepseek-ai/)
    short = raw
    for pref in ("@cf/openai/", "@cf/qwen/", "@cf/google/", "@cf/meta/", "@cf/zai-org/", "deepseek-ai/", "nvidia/", "google/", "openai/", "z-ai/", "qwen/", "moonshotai/", "minimaxai/", "prime-intellect/", "recursive/", "reflection/", "upstage/", "poolside/", "ZhipuAI/", "THUDM/", "Qwen/"):
        if short.lower().startswith(pref.lower()):
            short = short[len(pref):]
            break

    # 1. Model family detection
    if "deepseek" in low:
        fam, fam_lbl, fam_desc = "deepseek", "DeepSeek 深度求索", "推理、代码与中文写作全能王者"
    elif "glm" in low:
        fam, fam_lbl, fam_desc = "glm", "智谱 GLM", "中文理解强、工具调用稳、响应丝滑"
    elif "qwen" in low:
        fam, fam_lbl, fam_desc = "qwen", "通义千问 Qwen", "中英双语均衡、编程与逻辑极强"
    elif "gemini" in low or "gemma" in low:
        fam, fam_lbl, fam_desc = "gemini", "Google Gemini / Gemma", "百万级超长上下文、多模态全能"
    elif "gpt-oss" in low or low == "openai-fast":
        fam, fam_lbl, fam_desc = "gpt-oss", "OpenAI GPT-OSS", "OpenAI 开源旗舰架构，逻辑清晰"
    elif "nemotron" in low:
        fam, fam_lbl, fam_desc = "nemotron", "NVIDIA Nemotron", "英伟达大参数推理 & 视觉重器"
    elif "llama" in low:
        fam, fam_lbl, fam_desc = "llama", "Meta Llama", "经典高速开源主力，英文与代码极快"
    elif "kimi" in low or "minimax" in low or "step-" in low or "mimo" in low:
        fam, fam_lbl, fam_desc = "frontier-cn", "国产新锐旗舰 (Kimi / MiniMax / MiMo / Step)", "国产新一代高智商旗舰，长文本与创意出色"
    elif "doubao" in low or "coze" in low:
        fam, fam_lbl, fam_desc = "doubao", "字节豆包 / Coze", "国内极速响应，口语化中文与日常任务很顺"
    elif "hy4" in low or "hunyuan" in low:
        fam, fam_lbl, fam_desc = "hunyuan", "腾讯混元", "国内直连高并发，中文摘要与改写利器"
    elif "command-a" in low or "north-" in low:
        fam, fam_lbl, fam_desc = "cohere", "Cohere Command-A", "企业级 RAG、检索总结与精准指令遵循"
    else:
        fam, fam_lbl, fam_desc = "other", "高潜力开源 / 聚合路由", "社区高口碑免费旗舰与智能路由"

    # 2. Capability tags
    tags: list[str] = []
    if any(k in low for k in ("coding", "code", "coder", "qwen4", "qwen3.8", "deepseek-v4", "glm-5", "gpt-oss-120b", "flint", "intellect-4")):
        tags.append("coding")
    if any(k in low for k in ("reason", "r1", "v4", "kimi-k3", "minimax-m4", "step-5", "ultra", "super", "beam", "intellect-4", "120b", "397b", "550b", "glm-5.4", "glm-5.3", "qwen4", "gemma-4-31b")):
        tags.append("reasoning")
    if any(k in low for k in ("flash", "turbo", "fast", "lightning", "lite", "20b", "27b", "solar-mini")) or provider_id in ("groq",):
        tags.append("fast")
    if any(k in low for k in ("vl", "4v", "4.6v", "omni", "gemma-4", "gemini-", "vision", "mimo-v2.6")):
        tags.append("vision")
    if any(k in low for k in ("120b", "397b", "550b", "beam-contributor", "minimax-m4", "kimi-k3", "deepseek-v4-pro")):
        tags.append("giant")
    if any(k in low for k in ("gemini-", "kimi-k3", "qwen3.8-flash-next", "command-a")):
        tags.append("longctx")
    if not tags:
        tags.append("fast" if tier == "A" else "reasoning")

    # 3. Concise human tagline
    tag_phrases = {
        "giant": "超大参数重器",
        "coding": "写代码强",
        "reasoning": "深度思考",
        "vision": "支持视觉",
        "longctx": "超长上下文",
        "fast": "极速响应",
    }
    tagline = " · ".join(tag_phrases[t] for t in tags[:2])
    return {
        "family": fam,
        "familyLabel": fam_lbl,
        "familyDesc": fam_desc,
        "humanName": short,
        "tags": tags,
        "tagline": tagline,
    }


def build_free_model_catalog(*, include_markdown: bool = False) -> dict[str, Any]:
    """Build a structured, live Platform x Free Models showcase directory."""
    import model_quality

    settings = load_settings()
    min_tier = str(settings.get("minModelQualityTier") or "A").strip().upper()
    min_rank = model_quality.TIER_RANK.get(min_tier, model_quality.TIER_RANK["A"])
    accs = list_accounts_ui()

    platforms: list[dict[str, Any]] = []
    connected_pids: set[str] = set()
    family_map: dict[str, dict[str, Any]] = {}
    s_count = 0
    a_count = 0
    b_count = 0
    filtered_count = 0

    for a in accs:
        pid = str(a.get("providerId") or "")
        if not a.get("enabled") or not a.get("inPool") or is_retired_or_paid_provider(pid):
            continue
        connected_pids.add(pid)
        preset = PRESET_BY_ID.get(pid) or {}
        default_m = str(a.get("defaultModel") or "")
        mq = a.get("modelsWithQuality") or []
        active_models: list[dict[str, Any]] = []
        filtered_models: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        cn_direct = bool(preset.get("cnDirect"))
        is_keyless = bool(preset.get("isKeyless") or str(preset.get("tierBadge") or "").find("免Key") >= 0)
        eff_status = str(a.get("effectiveStatus") or "untested")
        plat_name = str(preset.get("name") or a.get("alias") or pid)
        plat_region = str(preset.get("regionLabel") or ("国内直连" if cn_direct else "海外免费"))
        daily_lim = int(a.get("dailyLimit") or 0)
        rem_today = int(a.get("remainingToday") or 0)
        rpm_lim = int(a.get("rpmLimit") or 0)

        for m in mq:
            mid = str(m.get("id") or "").strip()
            if not mid or mid in seen_ids:
                continue
            seen_ids.add(mid)
            tier = str(m.get("tier") or "B").upper()
            blocked = bool(m.get("blocked"))
            meta = _describe_model_for_humans(mid, pid, tier)
            item = {
                "id": mid,
                "humanName": meta["humanName"],
                "family": meta["family"],
                "familyLabel": meta["familyLabel"],
                "tags": meta["tags"],
                "tagline": meta["tagline"],
                "tier": tier,
                "score": int(m.get("score") or 0),
                "reason": str(m.get("reason") or ""),
                "isDefault": mid == default_m,
                "callModel": f"{pid}::{mid}",
            }
            if not blocked and model_quality.TIER_RANK.get(tier, 0) >= min_rank:
                active_models.append(item)
                if tier == "S":
                    s_count += 1
                elif tier == "A":
                    a_count += 1
                elif tier == "B":
                    b_count += 1
                # Aggregate into family showcase
                fk = meta["family"]
                f_entry = family_map.setdefault(fk, {
                    "family": fk,
                    "familyLabel": meta["familyLabel"],
                    "familyDesc": meta["familyDesc"],
                    "models": [],
                    "platformIds": set(),
                    "sCount": 0,
                    "aCount": 0,
                    "cnCount": 0,
                })
                f_entry["platformIds"].add(pid)
                if tier == "S":
                    f_entry["sCount"] += 1
                elif tier == "A":
                    f_entry["aCount"] += 1
                if cn_direct:
                    f_entry["cnCount"] += 1
                f_entry["models"].append({
                    **item,
                    "providerId": pid,
                    "providerName": plat_name,
                    "cnDirect": cn_direct,
                    "isKeyless": is_keyless,
                    "regionLabel": plat_region,
                    "healthy": eff_status == "healthy",
                    "remainingToday": rem_today,
                    "dailyLimit": daily_lim,
                    "rpmLimit": rpm_lim,
                })
            else:
                filtered_models.append(item)
                filtered_count += 1

        # Sort active models: strictly S > A > B first, then default within same tier, then score desc
        active_models.sort(
            key=lambda x: (
                -model_quality.TIER_RANK.get(x["tier"], 0),
                0 if x["isDefault"] else 1,
                -x["score"],
                x["id"].lower(),
            )
        )
        filtered_models.sort(
            key=lambda x: (
                -model_quality.TIER_RANK.get(x["tier"], 0),
                -x["score"],
                x["id"].lower(),
            )
        )
        pct_rem = round((rem_today / daily_lim) * 100, 1) if daily_lim > 0 else 0.0
        b_backup_n = sum(1 for x in active_models if x["tier"] == "B") + sum(1 for x in filtered_models if x["tier"] == "B")
        platforms.append({
            "accountId": a["id"],
            "providerId": pid,
            "name": plat_name,
            "alias": str(a.get("alias") or ""),
            "cnDirect": cn_direct,
            "isKeyless": is_keyless,
            "regionLabel": plat_region,
            "tierBadge": str(preset.get("tierBadge") or ""),
            "portalUrl": str(preset.get("portalUrl") or ""),
            "status": eff_status,
            "healthy": eff_status == "healthy",
            "defaultModel": default_m,
            "dailyLimit": daily_lim,
            "remainingToday": rem_today,
            "remainingPct": pct_rem,
            "quotaMode": str(a.get("quotaMode") or "calls"),
            "estDailyTokens": int(a.get("estDailyTokens") or 0),
            "estRemainingTokens": int(a.get("estRemainingTokens") or 0),
            "estDailyTokensLabel": str(a.get("estDailyTokensLabel") or ""),
            "estRemainingTokensLabel": str(a.get("estRemainingTokensLabel") or ""),
            "tokenBasis": str(a.get("tokenBasis") or ""),
            "rpmLimit": rpm_lim,
            "quotaNote": str(preset.get("quotaNote") or ""),
            "lastError": str(a.get("lastError") or "")[:140] if eff_status != "healthy" else "",
            "activeModels": active_models,
            "filteredModels": filtered_models,
            "sCount": sum(1 for x in active_models if x["tier"] == "S"),
            "aCount": sum(1 for x in active_models if x["tier"] == "A"),
            "bCount": b_backup_n,
            "families": sorted({x["family"] for x in active_models}),
        })

    # Sort platforms: healthy first, CN-direct first, more active S/A models first
    platforms.sort(
        key=lambda p: (
            0 if p["healthy"] else 1,
            0 if p["activeModels"] else 1,
            0 if p["cnDirect"] else 1,
            -p["sCount"],
            -len(p["activeModels"]),
            p["name"].lower(),
        )
    )

    families: list[dict[str, Any]] = []
    fam_order = ["deepseek", "glm", "qwen", "gemini", "gpt-oss", "nemotron", "frontier-cn", "llama", "doubao", "hunyuan", "cohere", "other"]
    for fk, fv in family_map.items():
        fv["models"].sort(key=lambda x: (-model_quality.TIER_RANK.get(x["tier"], 0), 0 if x["healthy"] else 1, 0 if x["cnDirect"] else 1, -x["score"], x["humanName"].lower()))
        families.append({
            "family": fv["family"],
            "familyLabel": fv["familyLabel"],
            "familyDesc": fv["familyDesc"],
            "platformCount": len(fv["platformIds"]),
            "modelCount": len(fv["models"]),
            "sCount": fv["sCount"],
            "aCount": fv["aCount"],
            "cnCount": fv["cnCount"],
            "models": fv["models"],
        })
    families.sort(key=lambda f: (fam_order.index(f["family"]) if f["family"] in fam_order else 99, -f["sCount"], -f["modelCount"]))

    unclaimed_presets: list[dict[str, Any]] = []
    for p in PROVIDER_PRESETS:
        pid = str(p.get("providerId") or "")
        if not pid or pid in connected_pids or is_retired_or_paid_provider(pid):
            continue
        models = [str(m) for m in (p.get("freeModels") or []) if m]
        unclaimed_presets.append({
            "providerId": pid,
            "name": str(p.get("name") or pid),
            "cnDirect": bool(p.get("cnDirect")),
            "regionLabel": str(p.get("regionLabel") or ("国内直连" if p.get("cnDirect") else "海外免费")),
            "tierBadge": str(p.get("tierBadge") or ""),
            "portalUrl": str(p.get("portalUrl") or ""),
            "quotaNote": str(p.get("quotaNote") or ""),
            "models": models[:8],
        })
    unclaimed_presets.sort(key=lambda x: (0 if x["cnDirect"] else 1, x["name"].lower()))

    retired_providers = [
        {
            "providerId": pid,
            "name": str((PRESET_BY_ID.get(pid) or {}).get("name") or pid),
            "reason": reason,
        }
        for pid, reason in RETIRED_FREE_PROVIDER_REASONS.items()
    ]

    healthy_plats = [p for p in platforms if p["healthy"]]
    cat_tok_src = healthy_plats if healthy_plats else platforms
    cat_tok_plats = [p for p in cat_tok_src if p.get("quotaMode") == "tokens"]
    cat_call_plats = [p for p in cat_tok_src if p.get("quotaMode") != "tokens"]
    cat_tok_pool_daily = sum(int(p.get("estDailyTokens") or 0) for p in cat_tok_plats)
    cat_tok_pool_rem = sum(int(p.get("estRemainingTokens") or 0) for p in cat_tok_plats)
    cat_call_pool_daily = sum(int(p.get("dailyLimit") or 0) for p in cat_call_plats)
    cat_call_pool_rem = sum(int(p.get("remainingToday") or 0) for p in cat_call_plats)
    cat_call_est_rem = sum(int(p.get("estRemainingTokens") or 0) for p in cat_call_plats)
    cat_est_daily_tok = sum(int(p.get("estDailyTokens") or 0) for p in cat_tok_src)
    cat_est_rem_tok = sum(int(p.get("estRemainingTokens") or 0) for p in cat_tok_src)
    summary = {
        "platformCount": len(platforms),
        "healthyPlatformCount": len(healthy_plats),
        "cnPlatformCount": sum(1 for p in platforms if p["cnDirect"]),
        "globalPlatformCount": sum(1 for p in platforms if not p["cnDirect"]),
        "keylessPlatformCount": sum(1 for p in platforms if p["isKeyless"]),
        "activeModelCount": s_count + a_count + b_count,
        "healthyModelCount": sum(len(p["activeModels"]) for p in platforms if p["healthy"]),
        "sTierModelCount": s_count,
        "aTierModelCount": a_count,
        "bTierModelCount": b_count,
        "bTierBackupCount": sum(p["bCount"] for p in platforms),
        "filteredModelCount": filtered_count,
        "unclaimedPresetCount": len(unclaimed_presets),
        "retiredPlatformCount": len(retired_providers),
        "tokenPoolCount": len(cat_tok_plats),
        "tokenPoolDaily": cat_tok_pool_daily,
        "tokenPoolRemaining": cat_tok_pool_rem,
        "tokenPoolDailyLabel": f"≈ {format_tokens_zh(cat_tok_pool_daily)} Tok" if cat_tok_pool_daily > 0 else "0 Tok",
        "tokenPoolRemainingLabel": f"≈ {format_tokens_zh(cat_tok_pool_rem)} Tok" if cat_tok_pool_rem > 0 else "0 Tok",
        "callPoolCount": len(cat_call_plats),
        "callPoolDaily": cat_call_pool_daily,
        "callPoolRemaining": cat_call_pool_rem,
        "callPoolEstRemainingTokensLabel": f"≈ {format_tokens_zh(cat_call_est_rem)} Tok" if cat_call_est_rem > 0 else "0 Tok",
        "estDailyTokens": cat_est_daily_tok,
        "estRemainingTokens": cat_est_rem_tok,
        "estDailyTokensLabel": f"≈ {format_tokens_zh(cat_est_daily_tok)} Tok",
        "estRemainingTokensLabel": f"≈ {format_tokens_zh(cat_est_rem_tok)} Tok",
    }

    out: dict[str, Any] = {
        "ok": True,
        "generatedAt": iso_now(),
        "minModelQualityTier": min_tier,
        "summary": summary,
        "families": families,
        "platforms": platforms,
        "unclaimedPresets": unclaimed_presets,
        "retiredProviders": retired_providers,
    }

    if include_markdown:
        lines = [
            f"# 算力泉 TokenSpring · 免费平台与模型全景清单",
            f"> 当前质量门槛：`{min_tier}` 级及以上 ｜ 已接入免费平台：**{summary['platformCount']} 家**（健康 **{summary['healthyPlatformCount']}** 家，国内直连 **{summary['cnPlatformCount']}** 家）｜ Token 池：**{summary['tokenPoolRemainingLabel']}**（{summary['tokenPoolCount']} 家）｜ 按次池：**{summary['callPoolRemaining']:,}/{summary['callPoolDaily']:,} 次/日**（{summary['callPoolCount']} 家）｜ 可用模型：**{summary['activeModelCount']} 个**（S 级 **{s_count}** / A 级 **{a_count}**）",
            "",
            "| 平台 | 线路 | 状态 | 计额方式与余量 | 可用免费模型（★为首选） |",
            "|------|------|------|----------------|--------------------------|",
        ]
        for pl in platforms:
            st = "健康" if pl["healthy"] else ("冷却/待检" if pl["status"] in ("cooldown", "untested") else "暂不可用")
            reg = "国内直连" if pl["cnDirect"] else ("免Key" if pl["isKeyless"] else pl["regionLabel"])
            if pl["activeModels"]:
                m_str = "、".join(
                    f"`[{m['tier']}] {m['id']}{' ★' if m['isDefault'] else ''}`"
                    for m in pl["activeModels"]
                )
            else:
                m_str = f"（仅 B 级兜底：{len(pl['filteredModels'])} 个）"
            if pl.get("quotaMode") == "tokens":
                q_col = f"按Token · {pl.get('estRemainingTokensLabel') or ''} ({pl['rpmLimit']} RPM)"
            else:
                q_col = f"按次 · {pl['remainingToday']}/{pl['dailyLimit']} 次 ({pl['rpmLimit']} RPM)"
            lines.append(f"| **{pl['name']}** | {reg} | {st} | {q_col} | {m_str} |")
        if retired_providers:
            lines.extend([
                "",
                "## 已过滤的付费 / 停用免费平台",
                "",
                "| 平台 | 过滤原因 |",
                "|------|----------|",
            ])
            for rp in retired_providers:
                lines.append(f"| {rp['name']} (`{rp['providerId']}`) | {rp['reason']} |")
        out["markdown"] = "\n".join(lines) + "\n"

    return out

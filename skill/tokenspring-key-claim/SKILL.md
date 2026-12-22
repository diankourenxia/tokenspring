---
name: tokenspring-key-claim
description: >-
  Guided one-page local Chrome CDP automation to log into free AI model providers
  (SiliconFlow, ModelScope, Zhipu BigModel, DashScope, Volcengine Ark, OpenRouter,
  Groq, NVIDIA NIM, Google AI Studio, Mistral, Cerebras) using user-supplied phone/SMS,
  QR scan, or email, then automatically capture/create API keys directly into
  TokenSpring (算力泉 http://127.0.0.1:8789/) and verify real balances. Use whenever
  the user wants to claim free AI API keys, log in and auto-enroll free providers
  via CDP, scan QR/enter SMS codes in one page, or add a new provider recipe.
---

# TokenSpring Key Claim (`tokenspring-key-claim`)

Automates guided login + API key enrollment into **算力泉 TokenSpring** (`http://127.0.0.1:8789/`) by attaching directly to the user's **CURRENT running Chrome browser** via Chrome's native Browser-level CDP WebSocket (`~/Library/Application Support/Google/Chrome/DevToolsActivePort` on `127.0.0.1:9222`) using flattened CDP sessions.

**Zero Playwright. Zero extra Chrome windows.** Reuses the user's already logged-in cookies and existing open tabs!

## Hard Safety Rules (Non-Negotiable)

1. **NEVER solve, click through, drag, or bypass CAPTCHAs or anti-bot checks** (Turnstile, reCAPTCHA, hCaptcha, Geetest, Aliyun slider/baxia, Tencent TCaptcha, Cloudflare challenge). When `stage === "captcha_required"` is returned, STOP automation immediately, call `focus` to activate that tab in Chrome, and ask the user to complete verification manually before continuing.
2. **NEVER print, log, or echo raw plaintext API keys.** Captured keys stay in server memory inside `cdp_claim_engine.py`, pass straight to `balance_checker.quick_authorize`, and are wiped immediately.
3. **NEVER bypass Chrome's remote debugging permission dialog or spawn Playwright / hidden browsers.** Always use the user's current Chrome `DevToolsActivePort` (`chrome://inspect/#remote-debugging`); the user clicks Chrome's native **Allow** button once per server session.
4. **NEVER close tabs the user opened themselves.** Only close tabs created by TokenSpring (`owned_by_tokenspring=True`); detach cleanly from reused user tabs.
5. **User-owned credentials only.** Only submit phone numbers, SMS codes, emails, or QR scans explicitly provided or performed by the user for their own accounts.

## Preferred Flow: Ultra-Minimal One-Phone UI (For Humans & Beginners)

Direct the user to `http://127.0.0.1:8789/` and click **「⚡ 同页登录领 Key」**:
1. **Enter phone ONCE at the top** (`输入一次手机号`) and toggle provider pills (unclaimed domestic CN providers such as `硅基流动` / `阿里魔搭` / `阿里云百炼` / `火山方舟` are pre-checked by default).
2. Click **「⚡ 一键发验证码」**: TokenSpring attaches to Current Chrome (`:9222`), auto-claims any already-logged-in provider immediately, ticks service agreements, pre-fills the single phone number across all checked providers, clicks send-SMS, and returns Chrome focus right back to `:8789`.
3. **Below the phone bar, each checked provider renders its own single row** with its own `[ 填短信验证码 ]` input + **`确认领 Key`** button (or inline QR code when scanning). Type the code and press `Enter` -> TokenSpring logs in, creates/extracts the API key, verifies real balance, enrolls into `auto:free`, and closes only the temporary tab it opened.
4. If any individual provider triggers a slider / CAPTCHA, ONLY that row highlights amber with a **`去过验证 ↗`** button (never bypassing CAPTCHAs).

## CLI Workflow (For AI Agents)

Make sure TokenSpring is running (`http://127.0.0.1:8789/health`), then run [cdp_claim_cli.py](./scripts/cdp_claim_cli.py):

```bash
# 1. Check current Chrome CDP status & list supported free providers
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py list

# 1b. Optional one-time connect (user clicks Allow once in their current Chrome)
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py connect

# 2. RECOMMENDED: One phone -> prepare all CN-direct providers concurrently!
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py \
  multi-prepare --cn-direct --phone 138XXXXXXXX
# Or explicit providers (use --no-send to fill phone without triggering SMS yet):
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py \
  multi-prepare siliconflow,modelscope,dashscope --phone 138XXXXXXXX

# 3. Poll status across all rows (auto-claims any row that completed QR / manual verification)
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py multi-state

# 4. Submit each provider's SMS code -> logs in + auto-claims Key into auto:free!
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py multi-code siliconflow 123456
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py multi-send siliconflow --phone 138XXXXXXXX

# 5. Clean up any temporary tabs opened by TokenSpring (never closes user tabs)
python3 .agents/skills/tokenspring-key-claim/scripts/cdp_claim_cli.py multi-close
```

## Extending Providers (Declarative Recipes)

All provider login URLs, key console URLs, login mode preferences, DOM selector candidates, and key prefix regexes live in the TokenSpring repository's single source of truth:
- `recipes/providers.json` (run `python3 scripts/sync_recipes.py` after edits)

## Architecture References

- Engine: `cdp_claim_engine.py`
- HTTP API (`/api/cdp/multi/*`, `/api/auto/sync`, `/v1/*`): `serve.py`
- Web UI: `app.html`

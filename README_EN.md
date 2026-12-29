<div align="center">

# TokenSpring

**Pool 20+ Free LLM Tiers into One Local OpenAI + Anthropic + MCP Gateway — Strictly \$0 on `auto:free`**

[![CI](https://github.com/diankourenxia/tokenspring/actions/workflows/ci.yml/badge.svg)](https://github.com/diankourenxia/tokenspring/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B_Zero_Deps-3b82f6.svg)](#install--run-macos--windows--linux--docker--rust)
[![Rust Gateway](https://img.shields.io/badge/Rust_Core-4.7MB_Single_Binary-f97316.svg)](rust-gateway/README.md)

[中文文档](README.md) ｜ **English** ｜ [Live Free Model Catalog](https://tokenspring.wodeapp.cn) ｜ [Rust Data-Plane Gateway](rust-gateway/README.md)

</div>

> **One local endpoint (`http://127.0.0.1:8789`)** exposing **OpenAI `/v1/chat/completions`**, **Anthropic `/v1/messages`** (drop-in for Claude Code), and **MCP JSON-RPC 2.0**.  
> Built specifically for **free-tier LLM pooling**: daily-resetting quota priority (`daily_quota_first`), S/A model quality gates (no weak 7B surprises in `auto:agent`), automatic 429 failover, 402/404 deprecated-model self-healing, verified paid-pitfall blocklists, shareable SVG savings cards, and an optional **4.72 MB single-binary Rust engine (6.35 MB idle RAM, 2,500+ req/s)**.

<p align="center">
  <img src="docs/savings-card-preview.svg" alt="TokenSpring Shareable Free Compute Savings Card" width="100%" />
</p>

> **Built-in Shareable Savings Trophy Card**: TokenSpring dynamically renders a zero-secret 1200×630 SVG report (`GET /api/stats/savings-card?format=svg`) from your real local free-pool usage, estimating saved API spend against commercial pricing. Click **Share Report** in the Web Console or open **Savings & Settings** in the NSH native desktop app to export the SVG card or copy ready-to-post X / Reddit / Xiaohongshu copy — plaintext API keys never touch the card.

---

## 30-Second Keyless Quickstart (Zero API Keys Needed!)

TokenSpring ships with built-in anonymous keyless drop-ins (**Kilo Code** & **OVHcloud AI Endpoints**) in [providers/custom.d/](providers/custom.d/), so you can make your first real streaming call in seconds without registering anywhere:

```bash
git clone https://github.com/diankourenxia/tokenspring.git && cd tokenspring
python3 serve.py --host 127.0.0.1 --port 8789

# 1. Test true SSE streaming immediately (response headers reveal routed provider & model)
curl -i -N http://127.0.0.1:8789/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"auto:free","stream":true,"messages":[{"role":"user","content":"Introduce yourself in one sentence"}]}'

# 2. Point Claude Code at your local free pool without touching ~/.claude/settings.json
ANTHROPIC_BASE_URL="http://127.0.0.1:8789" ANTHROPIC_API_KEY="sk-tokenspring-local" claude --model auto:agent
```

Open **http://127.0.0.1:8789/** to inspect live quota cards, paste additional free API keys (auto-detects provider prefixes like `sk-or-v1-`, `nvapi-`, `gsk_`, `AIza`, `ms-`), or click **Share Report** to export a zero-secret SVG savings card for X / Reddit / GitHub.

---

## Why TokenSpring vs. Existing Gateways?

| Capability | **TokenSpring** | LiteLLM | One-API / New-API | OpenRouter |
|---|---|---|---|---|
| **Built for** | **Personal/dev free-tier LLM pooling** | Enterprise proxy/SDK | Team billing & resale | Hosted aggregator |
| **Works in 30s with 0 keys** | **Yes** (built-in keyless drop-ins) | No | No | Account required |
| **Daily-resetting quota priority** | **Yes** (`daily_quota_first` burns expiring RPD first) | No | No | No |
| **S/A quality gate & pitfall guard** | **Yes** (blocks weak 7B/9B & 13 verified paid-only traps) | No | No | Partial |
| **402/404 model self-healing** | **Yes** (auto-fetches `/models` & promotes healthy sibling) | No | No | N/A |
| **OpenAI + Anthropic + MCP** | **All 3 built-in** | OpenAI + Anthropic | OpenAI + partial Anthropic | OpenAI |
| **Zero-dep footprint** | **Pure Python stdlib OR 4.72 MB Rust single binary** | Python + DB + Redis | Go + DB | Cloud SaaS |

---

## Install & Run (macOS / Windows / Linux / Docker / Rust)

### macOS & Linux (One-Line Installer + CLI + Background Service)
```bash
curl -fsSL https://raw.githubusercontent.com/diankourenxia/tokenspring/main/scripts/install.sh | bash
```

### Windows 10/11 (PowerShell — Creates Double-Click `Start-TokenSpring.bat`)
```powershell
irm https://raw.githubusercontent.com/diankourenxia/tokenspring/main/scripts/install.ps1 | iex
```

### Zero-Venv via `uvx`
```bash
uvx --from git+https://github.com/diankourenxia/tokenspring.git tokenspring-server --host 127.0.0.1 --port 8789
```

### Docker Compose
```bash
docker compose up -d
```

### Rust Single-Binary Gateway (4.72 MB, Zero Python, Embedded Web UI)
```bash
cd rust-gateway && cargo build --release
./target/release/tokenspring-gateway --host 127.0.0.1 --port 8789 --data-dir ../data
```
Pre-built binaries for `macos-arm64`, `macos-x64`, `linux-x64`, and `windows-x64.exe` are built via [`.github/workflows/release.yml`](.github/workflows/release.yml). Use `--control-plane-url http://127.0.0.1:8790` to run Rust as the high-speed data plane in front of the full Python control plane.

### Native Cross-Platform Desktop App via NSH (macOS AppKit / Windows Win32 / Linux GTK — No Electron)
Built with [Native Shell (NSH)](https://nsh.dev) in [`nsh-app/`](nsh-app/): native Menu Bar / System Tray, Launch-at-Login, 1-click key onboarding, model catalog search, live chat tester, and shareable savings card — works with both the Python and 4.72 MB Rust gateways:
```bash
nsh run nsh-app            # Launch native window with hot reload
bash nsh-app/package.sh    # Typecheck, headless UI tests, and build macOS .app + Windows .exe/.zip
```

---

## Reproducible Benchmarks: Python vs. Rust Data Plane

Measured locally against an isolated zero-jitter mock OpenAI JSON + SSE upstream (`python3 scripts/benchmark_gateways.py --requests 300 --stream-requests 150 --concurrency 16`, Apple Silicon / macOS):

| Engine | Footprint | Cold Start | Idle RSS | Load RSS (16c) | JSON Throughput | JSON p50 / p99 | SSE Throughput | SSE TTFT p50 / p99 |
|---|---|---|---|---|---|---|---|---|
| **Python 3.14** *(stdlib + Keep-Alive pool)* | Python 3.10+ | 295.8 ms | 44.80 MB | 46.52 MB | 571.5 req/s | 27.19 / 35.39 ms | 487.5 req/s | 21.58 / 29.09 ms |
| **Rust** *(Axum + Reqwest HTTP/2 + embedded UI)* | **4.72 MB binary** | **26.3 ms** *(11.2×)* | **6.35 MB** *(-86%)* | **10.52 MB** *(-77%)* | **2,548.5 req/s** *(4.5×)* | **5.48 / 15.90 ms** | **2,472.1 req/s** *(5.1×)* | **5.50 / 10.85 ms** |

---

## Top No-Card Permanent Free Tiers to Add Next

| Provider | Free Quota | Key Portal |
|---|---|---|
| **GroqCloud** | 1,000 RPD · LPU ultra-fast (Qwen / GPT-OSS / Llama) | [console.groq.com/keys](https://console.groq.com/keys) |
| **NVIDIA NIM** | 85+ hosted open models · 40 RPM | [build.nvidia.com](https://build.nvidia.com/settings/api-keys) |
| **Google AI Studio** | Gemini Flash free tier · 1M context | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| **OpenRouter** | 50 RPD on `:free` (1,000 RPD after \$10 lifetime top-up) | [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys) |
| **Cloudflare Workers AI** | 10,000 Neurons/day · 25+ models | [dash.cloudflare.com](https://dash.cloudflare.com/profile/api-tokens) |
| **ModelScope / Zhipu / SiliconFlow** | Generous CN direct free pools (Qwen / DeepSeek / GLM) | [ModelScope](https://modelscope.cn/my/myaccesstoken) · [Zhipu](https://open.bigmodel.cn/usercenter/apikeys) |
| **Kilo Code / OVHcloud** | Anonymous keyless endpoints (pre-configured!) | Built into `providers/custom.d/` |

---

## Client, Agent & MCP Integration

- **Cursor / Cline / OpenCode / Cherry Studio**: Base URL `http://127.0.0.1:8789/v1`, API Key `sk-tokenspring-local`, Model `auto:free` or `auto:agent`.
- **Claude Code**: `ANTHROPIC_BASE_URL=http://127.0.0.1:8789 ANTHROPIC_API_KEY=sk-tokenspring-local claude --model auto:agent` (`claude-*` / `gpt-5*` / `o3*` automatically map to `auto:agent`).
- **MCP Server (Stdio or Streamable HTTP `POST /mcp`)**:
  ```json
  {
    "mcpServers": {
      "tokenspring": {
        "command": "python3",
        "args": ["/path/to/tokenspring/mcp_server.py"]
      }
    }
  }
  ```
- **Shareable Savings Card API**: `GET /api/stats/savings-card` (JSON) or `GET /api/stats/savings-card?format=svg` (1200×630 trophy card).
- **Agent Discovery**: `GET /llms.txt` and `GET /api/agent/manifest`.

---

## Local-First Security Guarantees

- **Strict CSRF & Cross-Origin Guard**: Management endpoints (`/api/*`) reject untrusted browser `Origin` headers and `Sec-Fetch-Site: cross-site` requests with HTTP `403`, preventing drive-by web pages from altering your budget guard, accounts, or local CLI hooks.
- **`0600` Secret Storage**: `data/pool.json` and `data/settings.json` are written atomically with owner-only `0600` permissions on POSIX; plaintext API keys are never returned by any HTTP API, log, or SVG card.
- **Hard \$0 Isolation**: `auto:free`, `auto:strong`, and `auto:agent` strictly reject paid-only or card-gated providers.
- **No Anti-Bot Bypass**: Browser-assisted key claiming immediately pauses for human action on any CAPTCHA or verification widget.

---

## Contribute a Free Provider in 1 JSON File

Drop a single `.json` file into [providers/custom.d/](providers/custom.d/) (see [providers/README.md](providers/README.md)) and open a PR — GitHub Actions CI automatically validates the schema across Linux, macOS, Windows, and the Rust gateway crate.

Licensed under [MIT](LICENSE).

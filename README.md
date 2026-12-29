<div align="center">

# 算力泉 TokenSpring

**把全网免费大模型聚成一个本地 `OpenAI + Anthropic + MCP` 零成本网关**

[![CI](https://github.com/diankourenxia/tokenspring/actions/workflows/ci.yml/badge.svg)](https://github.com/diankourenxia/tokenspring/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B_Zero_Deps-3b82f6.svg)](#安装与启动矩阵)
[![Rust Gateway](https://img.shields.io/badge/Rust_Core-4.7MB_Single_Binary-f97316.svg)](rust-gateway/README.md)

**中文** ｜ [English](README_EN.md) ｜ [在线免费模型全景图鉴](https://tokenspring.wodeapp.cn) ｜ [Rust 单文件引擎](rust-gateway/README.md)

</div>

> **一个本地地址 `http://127.0.0.1:8789`**，同时吐出 **OpenAI `/v1/chat/completions` + Anthropic `/v1/messages`（直连 Claude Code）+ MCP JSON-RPC**。  
> 内置 **免 Key 开箱体验、日清零配额优先（`daily_quota_first`）、S/A 质量门禁屏蔽弱模型、402/404 过期模型自愈、付费坑平台黑名单、429 毫秒级切号、可分享省钱战报卡片**，以及仅 **4.72 MB / 6.35 MB 内存** 的可选 **Rust 单文件高性能网关**。

<p align="center">
  <img src="docs/savings-card-preview.svg" alt="算力泉 TokenSpring 免费算力省钱战报卡片预览" width="100%" />
</p>

> **内置特色功能 · 免费算力省钱战报卡片**：如上图所示，算力泉内置纯代码实时 SVG 战报引擎（`GET /api/stats/savings-card?format=svg`），按本机真实免费调用量与 Token 消耗自动估算节省的商用 API 费用，**全程严格脱敏、零明文 Key**。在 Web 控制台点右上角 **「分享战报」** 或在 NSH 原生桌面端打开 **「战报与设置」**，即可一键下载 1200×630 高清战报图或复制小红书 / 即刻 / X 分享文案。

---

## 30 秒免 Key 体验（不用注册、不用绑卡、零配置）

仓库已在 [providers/custom.d/](providers/custom.d/) 内置 **Kilo Code** 与 **OVHcloud AI Endpoints** 免 Key 匿名免费通道，启动后 **不填任何 API Key** 就能直接跑通第一次对话：

```bash
# 1. 启动服务（任选一种：源码 / uvx / Docker / Rust 单文件，见下方矩阵）
git clone https://github.com/diankourenxia/tokenspring.git && cd tokenspring
python3 serve.py --host 127.0.0.1 --port 8789

# 2. 立即实测（响应头自带真实命中平台与模型）
curl -i -N http://127.0.0.1:8789/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"auto:free","stream":true,"messages":[{"role":"user","content":"用一句话介绍你自己"}]}'

# 3. 直连 Claude Code（零改原配置，免费模型跑 Agent）
ANTHROPIC_BASE_URL="http://127.0.0.1:8789" ANTHROPIC_API_KEY="sk-tokenspring-local" claude --model auto:agent
```

打开控制台 **http://127.0.0.1:8789/**，点击右上角 **「分享战报」** 即可一键生成高清 SVG 省钱战报图与小红书 / X 分享文案；粘贴已有 Key 或打开 Chrome 侧边栏即可把免费池扩容到 **10+ 平台 / 日均数万次调用**。

---

## 为什么选择 TokenSpring？（与主流网关对比）

| 能力维度 | **算力泉 TokenSpring** | LiteLLM | One-API / New-API | OpenRouter |
|---|---|---|---|---|
| **定位** | **个人/开发者本地免费算力聚流中枢** | 企业通用 SDK/代理 | 团队商业分发计费 | 云端聚合商 |
| **零 Key 开箱即用** | 内置匿名免费通道，30 秒直连 | 否 | 否 | 需注册 |
| **日清零配额优先 (`daily_quota_first`)** | **原生支持**（先烧零点清空额度） | 否 | 否 | 否 |
| **402/404 过期模型自愈 & 避坑黑名单** | **自动拉 `/models` 自愈 + 实测过滤 13 家伪免费** | 否 | 否 | 部分 |
| **弱模型过滤（S/A 质量门禁）** | **内置**（`auto:agent` 自动剔除 7B–9B 弱模型） | 否 | 否 | 否 |
| **双协议 + MCP 三合一** | **OpenAI + Anthropic `/v1/messages` + MCP** | OpenAI / Anthropic | OpenAI / 部分 Anthropic | OpenAI |
| **内置一键领 Key 闭环** | **Chrome 侧边栏同页收割 + 前缀自动识别** | 否 | 否 | 否 |
| **部署门槛与内存** | **0 依赖 Python（45 MB）或 Rust 单文件（4.7 MB / 6.3 MB RSS）** | Python + DB + Redis | Go + MySQL/SQLite | 云端托管 |

---

## 安装与启动矩阵（Win / macOS / Linux / Docker / Rust）

### 1. macOS / Linux 一行脚本（自动配置 CLI 与开机自启）
```bash
curl -fsSL https://raw.githubusercontent.com/diankourenxia/tokenspring/main/scripts/install.sh | bash
```

### 2. Windows 10/11 一行 PowerShell（自动生成桌面双击启动器 `Start-TokenSpring.bat`）
```powershell
irm https://raw.githubusercontent.com/diankourenxia/tokenspring/main/scripts/install.ps1 | iex
```

### 3. `uvx` 零虚拟环境一行启动
```bash
uvx --from git+https://github.com/diankourenxia/tokenspring.git tokenspring-server --host 127.0.0.1 --port 8789
```

### 4. Docker / NAS 一键部署
```bash
docker compose up -d
```

### 5. Rust 单文件高性能网关（4.72 MB，零 Python 依赖，内嵌完整 Web 控制台）
```bash
cd rust-gateway && cargo build --release
./target/release/tokenspring-gateway --host 127.0.0.1 --port 8789 --data-dir ../data
```
*(发布 Tag 后 GitHub Actions 会自动在 Releases 产出 `macos-arm64` / `macos-x64` / `linux-x64` / `windows-x64.exe` 单文件与 `SHA256SUMS.txt`；也支持 `--control-plane-url http://127.0.0.1:8790` 混合模式，让 Rust 接管 100% 推理流量、Python 提供 CDP 领 Key 与发掘功能。)*

### 6. NSH 原生跨端桌面 App（macOS AppKit + Windows Win32 + Linux GTK，非 Electron）
基于 [Native Shell (NSH)](https://nsh.dev) 构建的原生桌面客户端（[nsh-app/](nsh-app/)）：原生菜单栏 / 系统托盘常驻、开机自启、快速粘 Key、免费模型检索、极速试调台与省钱战报一键复制，无缝对接 Python 与 4.7 MB Rust 网关：
```bash
# 本地开发热重载（AppKit / Win32 / GTK）
nsh run nsh-app

# 一键校验、无头交互测试并打包 macOS .app (28 MB) + Windows .exe/.zip (27 MB)
bash nsh-app/package.sh
```

---

## 实机性能基准：Python（Keep-Alive 优化版）vs Rust 单文件引擎

使用仓库内置的无外部网络抖动压测脚本（`python3 scripts/benchmark_gateways.py --requests 300 --stream-requests 150 --concurrency 16`，Apple Silicon / macOS 实测，可自行复现）：

| 引擎 | 分发体积 | 冷启动至 `/health` | 空闲内存 (RSS) | 16 并发峰值内存 | JSON 吞吐 (16c) | JSON 延迟 p50 / p99 | 真流式 SSE 吞吐 (16c) | SSE 首字 TTFT p50 / p99 |
|---|---|---|---|---|---|---|---|---|
| **Python 3.14（零依赖 stdlib + Keep-Alive 池）** | 需 Python 3.10+ | 295.8 ms | 44.80 MB | 46.52 MB | 571.5 req/s | 27.19 / 35.39 ms | 487.5 req/s | 21.58 / 29.09 ms |
| **Rust（Axum + Reqwest HTTP/2 + 内嵌 UI）** | **4.72 MB 单文件** | **26.3 ms** *(11.2×)* | **6.35 MB** *(-86%)* | **10.52 MB** *(-77%)* | **2,548.5 req/s** *(4.5×)* | **5.48 / 15.90 ms** | **2,472.1 req/s** *(5.1×)* | **5.50 / 10.85 ms** |

---

## 推荐优先领的「永久免费」大厂清单

| 平台 | 区域 / 特点 | 免费额度 | 领 Key 入口 |
|---|---|---|---|
| **阿里魔搭 ModelScope** | 国内直连 · 永久免费 | 约 **200–2,000 次/天**（Qwen / DeepSeek） | [获取 Access Token](https://modelscope.cn/my/myaccesstoken) |
| **智谱 BigModel** | 国内直连 · 永久免费 | `glm-4-flash` / `glm-5.3-flash` 永久免费 | [API Keys](https://open.bigmodel.cn/usercenter/apikeys) |
| **硅基流动 SiliconFlow** | 国内直连 · 永久免费 | 开源模型永久免费 + 新人券 | [API 密钥](https://cloud.siliconflow.cn/account/ak) |
| **GroqCloud** | 海外 LPU 极速 · 免卡免手机 | **1,000 次/天**（Qwen / GPT-OSS / Llama） | [Groq Console](https://console.groq.com/keys) |
| **OpenRouter** | 海外聚合 · 免卡免手机 | `:free` 50 次/天（累计充 \$10 永久解锁 **1,000 次/天**） | [OpenRouter Keys](https://openrouter.ai/settings/keys) |
| **NVIDIA NIM** | 海外大厂 · 40 RPM | 85+ 免费模型（Qwen / Nemotron / Kimi / GLM） | [NVIDIA Build](https://build.nvidia.com/settings/api-keys) |
| **Cloudflare Workers AI** | 海外大厂 · 免卡免手机 | **10,000 Neurons/天**（25+ 模型） | [Cloudflare API Tokens](https://dash.cloudflare.com/profile/api-tokens) |
| **Google AI Studio** | 海外大厂 · 免卡 | Gemini Flash 免费层 · 1M 上下文 | [Google AI Studio](https://aistudio.google.com/apikey) |
| **Kilo Code / OVHcloud** | 免注册 · 免 Key 匿名 | 免费自动路由 / 欧洲云厂匿名端点 | 已内置 `providers/custom.d/` |

---

## 客户端、SDK、CLI 与 MCP 接入

### 1. Cursor / Cline / Cherry Studio / ChatBox / OpenCode
- **Base URL**：`http://127.0.0.1:8789/v1`
- **API Key**：`sk-tokenspring-local`
- **Model**：`auto:free`（纯免费 0 元）｜ `auto:strong`（仅 S 级旗舰）｜ `auto:agent`（强工具调用）

### 2. Claude Code（原生 Anthropic `/v1/messages`）
```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8789"
export ANTHROPIC_API_KEY="sk-tokenspring-local"
claude --model auto:agent
```

### 3. MCP Server 零依赖接入（Cursor / Claude Desktop / Windsurf / Antigravity / Cline）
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
也支持 Streamable HTTP JSON-RPC 2.0 端点 `POST http://127.0.0.1:8789/mcp`（内置 6 个工具：`tokenspring_status` / `tokenspring_list_models` / `tokenspring_chat` / `tokenspring_quality_audit` / `tokenspring_discover` / `tokenspring_retired_providers`）。

### 4. 内置零依赖 SDK & 全局 CLI
```bash
tokenspring status                                              # 查看号池健康度与实时并发队列
tokenspring ask -m auto:free --stream --meta "用一句话介绍算力泉"
git diff | tokenspring ask -m auto:free "总结这份改动"
tokenspring review                                              # 今日配额利用率复盘
```
Node ESM (`sdk/tokenspring.mjs`) 与 Python (`sdk/tokenspring.py`) 零依赖客户端同样可直接引入。

---

## 虚拟路由与核心 API 速查

| `model` / 接口 | 说明 |
|---|---|
| `auto:free` / `auto:strong` / `auto:daily-free` | 纯免费智能路由 / 仅 S 级旗舰 / 日清零优先（严格 0 元） |
| `auto:agent` / `auto:cn-free` / `auto:global-free` | 强工具调用池（`claude-*`/`gpt-5*`/`o3*` 自动映射）/ 国内直连 / 海外免费池 |
| `provider:<id>` / `<provider>::<model>` | 固定走指定平台或精确指定某家某模型 |
| `GET /api/stats/savings-card?format=svg` | 生成 1200×630 高清可分享「免费算力省钱战报」SVG 卡片与 JSON 统计 |
| `GET /api/models/catalog` / `GET /api/quality/audit` | 全网免费模型图鉴 API 与 S/A/B/C/BLOCK 质量分级审计 |
| `GET /api/review/daily` / `GET /api/scheduler/status` | 每日配额利用率复盘与三级优先级调度器负载 |
| `GET /llms.txt` / `GET /api/agent/manifest` | 面向 AI Agent 的自动发现清单 |

---

## 本地安全与隐私红线

- **严防跨站 CSRF / 恶意网页操控**：管理面 `/api/*` 默认拦截所有非同源/非浏览器扩展的跨站请求（校验 `Origin` 与 `Sec-Fetch-Site: cross-site`，非法来源一律 `403`）。
- **最小权限落盘**：`data/pool.json` 与 `data/settings.json` 原子写入并强制设置 POSIX `0600` 权限，仅当前本机用户可读；所有接口、战报卡片与日志严格脱敏，绝不回传明文 Key。
- **绝不误花余额**：`auto:free` / `auto:strong` / `auto:agent` 硬隔离所有付费或实测要求绑卡/402 的平台。
- **绝不绕过人机验证**：同页领 Key 遇滑块或验证码立即暂停交回用户本人操作。

---

## 贡献新免费平台（1 个 JSON 提 PR）

发现新的 OpenAI 兼容免费大模型渠道？只需在 [providers/custom.d/](providers/custom.d/) 新增一个 `.json` 文件（参考 [providers/README.md](providers/README.md)），GitHub Actions CI 会自动校验格式并运行全套跨平台单测（Linux / macOS / Windows + Rust）。

- **架构索引**：[AGENTS.md](AGENTS.md) ｜ **演进路线**：[ROADMAP.md](ROADMAP.md)
- **开源协议**：[MIT License](LICENSE)

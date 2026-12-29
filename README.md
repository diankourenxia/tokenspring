# 算力泉 TokenSpring — 本地多供应商免费 AI API 聚流中枢

- **在线免费模型全景图鉴（WodeApp Runtime）**：https://tokenspring.wodeapp.cn
- **开源 GitHub 仓库**：https://github.com/diankourenxia/tokenspring
- **本机双协议网关 + MCP**：OpenAI `http://127.0.0.1:8789/v1` ｜ Anthropic `http://127.0.0.1:8789/v1/messages` ｜ HTTP MCP `POST http://127.0.0.1:8789/mcp` ｜ Stdio MCP `python3 mcp_server.py`

> **零第三方依赖（纯 Python 3.10+ 标准库）**，把全网免费大模型额度、免 Key 匿名网关与国内直连免费 GPU 集群聚成**一个本地 OpenAI + Anthropic + MCP 三合一免费算力中枢（`http://127.0.0.1:8789`）**。  
> 内置**免费模型全景图鉴（多色家族/场景视图）、S/A/B 质量分级与弱模型过滤、持续免费模型自动发掘、付费/停用平台自动避坑、日清零配额优先路由、402/404 自动自愈、优先级队列防拥挤流控、零依赖 SDK 与全局 CLI**。

---

## 核心特性

- **双协议真流式网关**：同时兼容 OpenAI `/v1/chat/completions`（含 `tools` / `response_format` / 真流式 SSE）与 Anthropic `/v1/messages`（Claude Code 免改订阅直连）。
- **智能路由与模型自愈**：
  - `daily_quota_first` 自动优先消耗午夜清零的免费日额度，再平滑过渡到限时体验包与永久免费兜底。
  - `auto:agent` 专为多工具调用与长上下文筛选强模型，并自动映射 `claude-*` / `gpt-5*` / `o3*` 别名。
  - 长上下文防撞窗（自动跳过小窗口通道）、单账号多模型轮转、402/404/410 异步模型自愈。
- **零依赖防拥挤调度器（`scheduler.py`）**：
  - **高 / 中 / 低三级优先级队列**：Claude Code（`/v1/messages`）、`auto:agent` 与交互式请求自动优先于后台批量任务，支持 `X-TokenSpring-Priority: high|normal|low`。
  - **在途负载均衡 + 本地 60 秒 RPM 预限流**：自动将突发流量均匀摊开到空闲通道，在撞到上游 429 之前就主动切到下一家。
  - **全局有界批量队列 + 背压保护**：多项目同时提交批量任务时自动排队依次运行，队列爆满时返回规范 `429` + `Retry-After`。
- **多端即插即用**：Web 控制台、零依赖 Node ESM & Python SDK（`sdk/`）、全局 CLI（`tokenspring`）、Chrome 侧边栏扩展、macOS 菜单栏 App、AI Agent 自动发现（`/llms.txt` & `/api/agent/manifest`）以及每日配额利用率复盘（`/api/review/daily`）。
- **本地安全红线**：API Key 仅保存在本机 `data/pool.json`（已 `.gitignore`），所有 API 返回与日志零明文暴露；`auto:free` / `auto:agent` 严格屏蔽纯付费渠道，绝不误花余额。

---

## 3 分钟快速上手

### 第 1 步：启动本地服务（仅需 Python 3.10+）

```bash
# 方式 A：直接前台运行（推荐首次试用）
python3 serve.py --host 127.0.0.1 --port 8789

# 方式 B：macOS 设为后台常驻自启（LaunchAgent）
bash scripts/install_launchagent.sh

# 可选：安装全局 `tokenspring` CLI 到 ~/.local/bin/tokenspring
bash scripts/install_cli.sh
```

启动后打开浏览器访问：
- **主控制台**：http://127.0.0.1:8789/
- **免费模型全景图鉴（多色家族 / 场景筛选 / 一键实测）**：http://127.0.0.1:8789/#models
- **交互式流式试调台 & MCP / 代码接入**：http://127.0.0.1:8789/#ai
- **批量跑文案 / 翻译 / 评测台**：http://127.0.0.1:8789/#batch
- **新手教程与快捷跳转页**：http://127.0.0.1:8789/#guide
- **在线公开展示站（含模型目录、MCP 配置与路径速查）**：https://tokenspring.wodeapp.cn

### 第 2 步：接入免费通道（3 种任选）

1. **免注册免 Key 直接用**：仓库已在 `providers/custom.d/` 内置 **Kilo Code** 与 **OVHcloud AI Endpoints** 匿名免费端点，开箱即可体验。
2. **粘贴已有 API Key**：点首页右上角 **「+ 粘 Key 授权」**（支持多行批量粘贴），自动识别厂商（`ms-` / `nvapi-` / `gsk_` / `sk-or-v1-` / `AIza` / `pk-` / `rl_` / `ak_` / `ifu_` / `sk-bl-` / `sk-orca-` / `op-` / `st_` 等）、探活测速并入池。
3. **同页一键自动领 Key**：点首页 **「⚡ 同页登录领 Key」**，复用你当前 Chrome 登录态批量自动收割入池（遇人机验证自动交回用户本人完成，绝不绕过验证码）。

---

## 推荐优先领的「永久免费」大厂清单

优先配齐下面几家每日自动刷新的永久免费大厂就够长期零成本使用：

| 平台 | 区域 / 特点 | 免费额度 | 领 Key 入口 |
|---|---|---|---|
| **阿里魔搭 ModelScope** | 国内直连 · 永久免费 | 约 **2,000 次/天**（Qwen / DeepSeek） | [获取 Access Token](https://modelscope.cn/my/myaccesstoken) *(需验证邮箱)* |
| **智谱 BigModel** | 国内直连 · 永久免费 | `glm-4-flash` 永久免费 | [API Keys](https://open.bigmodel.cn/usercenter/apikeys) |
| **硅基流动 SiliconFlow** | 国内直连 · 永久免费 | 开源模型永久免费 + 新人券 | [API 密钥](https://cloud.siliconflow.cn/account/ak) |
| **GroqCloud** | 海外 LPU 极速 · 免卡免手机 | **1,000 次/天**（Qwen / Llama） | [Groq Console](https://console.groq.com/keys) |
| **OpenRouter** | 海外聚合 · 免卡免手机 | `:free` 50 次/天（累计充 \$10 永久解锁 **1,000 次/天**） | [OpenRouter Keys](https://openrouter.ai/settings/keys) |
| **NVIDIA NIM** | 海外大厂 · 40 RPM | 85+ 免费模型（Qwen / Nemotron 等） | [NVIDIA Build](https://build.nvidia.com/settings/api-keys) |
| **Cloudflare Workers AI** | 海外大厂 · 免卡免手机 | **10,000 Neurons/天**（25+ 模型） | [Cloudflare API Tokens](https://dash.cloudflare.com/profile/api-tokens) |
| **Google AI Studio** | 海外大厂 · 免卡 | Gemini Flash 免费层 · 1M 上下文 | [Google AI Studio](https://aistudio.google.com/apikey) |
| **Kilo Code / OVHcloud** | 免注册 · 免 Key 匿名 | 免费自动路由 / 欧洲云厂匿名端点 | 已内置 `providers/custom.d/` |

---

## 客户端、SDK 与 CLI 接入示例

### 1. Cursor / Cline / Cherry Studio / ChatBox / OpenCode
任意支持 OpenAI 兼容协议的工具里填写：
- **Base URL**：`http://127.0.0.1:8789/v1`
- **API Key**：`sk-tokenspring-local`（本机默认免鉴权，任意非空串均可）
- **Model**：`auto:free`（纯免费自动切号，严格 0 元）或 `auto:agent`（强工具调用免费池）

### 2. Claude Code（原生 Anthropic `/v1/messages` 协议直连，不改原有订阅配置）
```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8789"
export ANTHROPIC_API_KEY="sk-tokenspring-local"
claude --model auto:agent
```
*(在 Web 控制台「CLI 桥接」中可一键生成无侵入别名命令 `claude-free` / `codex-free`，完全不动 `~/.claude/settings.json`。)*

### 3. 零依赖内置 SDK（Node ESM & Python）

**Node.js 18+（零 npm 依赖）：**
```js
import { chat, chatJson, stream, batch, dailyReview } from './sdk/tokenspring.mjs';

const { text, provider, model } = await chat('用一句话介绍算力泉', { model: 'auto:free', priority: 'high' });
const { data } = await chatJson('返回 JSON: {"ok": true, "tags": ["llm", "free"]}');
```

**Python 3.10+（零 pip 依赖，对 `127.0.0.1` 自动绕过系统代理）：**
```python
import sys; sys.path.insert(0, "./sdk")
from tokenspring import chat, chat_json, stream, batch, daily_review

res = chat("用一句话介绍算力泉", model="auto:free", priority="high")
print(res["provider"], res["model"], res["text"])
```

### 4. 全局 CLI（`tokenspring`）
```bash
tokenspring status                                              # 查看号池健康度与实时并发队列
tokenspring ask -m auto:free --stream --meta "用一句话介绍你自己"
git diff | tokenspring ask -m auto:free "总结这份改动"
printf "1+1\n2+3\n" | tokenspring batch -t "只答数字: {{input}}" -c 2 --json
tokenspring review                                              # 查看今日配额利用率复盘
```

### 5. 标准 OpenAI SDK / cURL
```bash
curl -i -N -s http://127.0.0.1:8789/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-TokenSpring-Priority: high" \
  -d '{"model":"auto:free","stream":true,"messages":[{"role":"user","content":"Hello"}]}'
# 响应头自带 X-TokenSpring-Provider / X-TokenSpring-Model / X-TokenSpring-Priority / X-TokenSpring-Queue-Wait-Ms
```

### 6. MCP Server 零依赖一键接入（Cursor / Claude Desktop / Windsurf / Antigravity / Cline）

支持 **Stdio** 与 **Streamable HTTP JSON-RPC 2.0** 双传输协议，内置 6 个实用工具：`tokenspring_status`、`tokenspring_list_models`、`tokenspring_chat`、`tokenspring_quality_audit`、`tokenspring_discover`、`tokenspring_retired_providers`。

**方式 A：Stdio MCP（直接写入客户端 `mcp.json`）**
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

**方式 B：HTTP JSON-RPC MCP（本机常驻网关直连）**
- 端点：`POST http://127.0.0.1:8789/mcp`
- 工具清单：`GET http://127.0.0.1:8789/api/mcp/tools`

---

## 虚拟路由速查表

| `model` 参数 | 说明 |
|---|---|
| `auto:free` | **默认推荐**：全部免费渠道轮询（默认 A 级及以上质量门禁），日清零配额优先，遇 429/超时秒切，严格 0 元 |
| `auto:strong` | **高要求首选**：仅调度 **S 级旗舰免费模型**（如 DeepSeek V4.1 / Qwen 4 / GLM 5.3 / GPT-OSS 120B / Gemma 4 31B），绝不降级到弱模型 |
| `auto:agent` | 专为 Agent / 代码工具调用精选的高上下文强免费池（`claude-*` / `gpt-5*` / `o3*` 自动别名映射） |
| `auto:agent-smart` | 强免费 Agent 池优先 + 预算受控的低价付费兜底（需手动开启） |
| `auto:cn-free` | 仅走国内直连低延迟免费池（免代理） |
| `auto:global-free` | 仅走海外主力免费池（自动使用系统代理） |
| `auto:coding-free` | 优先调度适合代码生成的免费模型 |
| `auto:vision-free` | 优先调度支持多模态视觉的免费模型 |
| `auto:smart` | 免费优先 + 低价付费兜底（默认关闭，受每日人民币限额熔断保护） |
| `provider:<id>` | 固定走某一家（如 `provider:modelscope`、`provider:nvidia-nim`） |
| `<provider>::<model>` | 精确指定某家某模型（如 `openrouter::openrouter/free`、`zhipu::glm-4-flash`） |

---

## 并发流控、队列与利用率复盘 API

| 接口 | 说明 |
|---|---|
| `GET /health` | 服务健康状态、号池摘要与调度器实时负载（`inFlight` / `queued` / `runningBatchJobs` / `queuedBatchJobs`） |
| `GET /api/scheduler/status` | 调度器详细实时状态（按优先级在途数、排队数、各通道 60 秒 RPM、累计流控指标） |
| `GET /api/review/daily` | 每日配额利用率复盘（支持 `?date=YYYY-MM-DD&format=json\|md&save=0\|1`） |
| `POST /api/review/daily` | 生成并归档当日复盘至 `data/daily-reviews/YYYY-MM-DD.md` |
| `GET /api/reviews` | 列出已归档的历史复盘报告 |
| `GET /api/models/catalog` | 免费平台与模型全景图鉴 API（支持 `?format=json\|md`，含家族分组、能力标签、余量与已屏蔽付费平台清单） |
| `GET /api/quality/audit` | 模型质量分级（`S/A/B/C/BLOCK`）与黑名单审计报告 |
| `GET /api/discovery/status` | 持续免费模型发掘状态与机会榜（`POST /api/discovery/run` 立即触发扫描） |
| `POST /mcp` / `GET /api/mcp/tools` | 零依赖 MCP JSON-RPC 2.0 端点与 6 个工具清单（同 `python3 mcp_server.py`） |
| `GET /llms.txt` | 面向 AI Agent 的纯文本能力清单与实时可用通道列表 |
| `GET /api/agent/manifest` | 机器可读 JSON 清单（端点、MCP 配置、GitHub 地址、路由、SDK 路径、预算护栏） |

调度参数均可在 `data/settings.json` 或 `POST /api/settings` 中实时热调整：`maxGlobalInFlight`（默认 `16`）、`maxBatchInFlight`（默认 `4`）、`maxQueueDepth`（默认 `64`）、`maxConcurrentBatchJobs`（默认 `2`）。

---

## 测试与全池体检

```bash
# 运行全部单元测试
python3 -m unittest discover -s tests -v

# 端到端协议回归（OpenAI + Anthropic 非流式 & 真流式 SSE）
python3 scripts/verify_e2e.py

# 全池所有在池渠道并发测速排行榜
python3 scripts/verify_e2e.py --all-channels
```

---

## 扩展生态与开源协议

- **热插拔自定义渠道**：往 `providers/custom.d/` 放入单个 `.json` 即可接入任意 OpenAI 兼容渠道，详见 [providers/README.md](providers/README.md)
- **Chrome 侧边栏扩展**：加载 `chrome-extension/`，同页自动收割已登录平台 Key
- **macOS 菜单栏 App**：`bash macos-app/build.sh` 本地编译安装（默认 ad-hoc 签名，无需开发者证书）
- **架构索引与贡献说明**：详见 [AGENTS.md](AGENTS.md) 与 [ROADMAP.md](ROADMAP.md)
- **开源协议**：[MIT License](LICENSE)

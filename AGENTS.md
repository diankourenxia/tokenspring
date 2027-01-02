# 算力泉 TokenSpring — 独立 AI API 聚合与多渠道中枢（Agent / 贡献者索引）

**定位**：面向个人、开发者与 AI Agent 的**本地多供应商 API 聚合中枢**。统一收敛全网免费额度、低价渠道与自建通道，对外提供标准 OpenAI 兼容网关（`http://127.0.0.1:8789/v1`）、零跳转一键领 Key、真实余额与模型自愈巡检、批量并发引擎、以及多端入口（Web / Chrome 侧边栏 / macOS 菜单栏 App / CLI / Agent Skill）。

**架构形态**：独立零依赖仓库（Python 3.10+ 标准库驱动）
**常驻服务**：`com.tokenspring.gateway`（`http://127.0.0.1:8789`）+ 可选 macOS 菜单栏 App（`macos-app/`）

---

## 1. 目录地图

| 路径 | 职责 |
|------|------|
| `serve.py` | 主 HTTP 服务、OpenAI `/v1/*` & Anthropic `/v1/messages` 真流式网关、HTTP MCP（`POST /mcp`、`GET /api/mcp/tools`）、管理面跨站 CORS/CSRF 守卫、省钱战报卡片（`GET /api/stats/savings-card`）、免费模型全景接口（`/api/models/catalog`）、后台智能退避巡检线程 |
| `rust-gateway/` | 可选单文件 Rust 高性能数据面网关（Axum + Tokio + Reqwest HTTP/2 连接池 + 内嵌 `app.html`，~4.7 MB 单文件 / ~6.3 MB 空闲内存，100% 兼容 `data/pool.json`） |
| `mcp_server.py` | 零依赖 MCP Server（Stdio `python3 mcp_server.py` + 供 `serve.py` 复用的 JSON-RPC 2.0 处理器，暴露状态/模型检索/免费对话/质量审计/发掘/避坑清单 6 个工具） |
| `publish-runtime.mjs` | 一键发布 WodeApp Runtime 公开展示站（`https://tokenspring.wodeapp.cn`，含脱敏免费模型全景图鉴、MCP 配置、接口路径与 GitHub 仓库入口） |
| `gateway_engine.py` | 虚拟智能路由（`auto:free` / `auto:strong` / `auto:daily-free` / `auto:agent` / `auto:agent-smart` / `auto:cn-free` / `auto:smart` / `auto:paid` / `account:<id>`）、模型名别名映射（`claude-*`/`gpt-5*`/`o3*` → `auto:agent`）、`daily_quota_first` 日清零优先策略、长上下文防撞窗选路、单账号多模型轮转、`tools`/`response_format` 透传、真流式 SSE 透传、402/404 异步模型自愈、批量并发引擎 |
| `model_quality.py` | 模型质量分级与过滤引擎（`S/A/B/C/BLOCK` 分级、`minModelQualityTier` 门槛、`blockedModelPatterns` 黑名单、3 合 1 指令+算术+JSON 发掘质检门禁、`GET /api/quality/audit`、`tokenspring quality`） |
| `scheduler.py` | 零依赖并发流控与优先级调度器（`high`/`normal`/`low` 全局闸门与背压 429、单通道在途并发上限与负载感知路由、60 秒本地 RPM 滑动窗口预限流、全局有界批量任务队列） |
| `anthropic_adapter.py` | Anthropic `/v1/messages` 协议双向转换（非流式 + 真流式 SSE、`tool_use`/`tool_result`、JSON Schema 清洗），供 `claude-free` 等客户端免改订阅直连 |
| `alerts.py` | 去重本地告警引擎（macOS 通知 + 飞书/企微/钉钉/通用 Webhook + `/api/alerts` 待办流） |
| `pool_store.py` | 多供应商/多号池持久化存储、每日预算闸门、`providers/custom.d/*.json` 热插拔渠道加载与热重载、本地 `.env` 自动导入 |
| `balance_checker.py` | 真实余额接口查询、精确错误归因与指数退避、Key 前缀自动识别、400/404 过期模型自动自愈（`_auto_heal_account_model`）、`/llms.txt` 与 `/api/agent/manifest` |
| `cdp_claim_engine.py` | 原生 Chrome CDP 登录/领 Key 引擎（仅读取仓库内 `recipes/providers.json`） |
| `cli_bridge.py` | 本地官方云 CLI（`bl` / `ve arkcli` / `thcli`）与消费端（`claude-free` / `codex-free` / `opencode`）并发带缓存检测与无侵入别名安装 |
| `daily_review.py` / `scripts/daily_review.py` | 每日配额利用率复盘引擎与 CLI（支撑 `GET/POST /api/review/daily`、`GET /api/reviews` 与定时复盘任务） |
| `sdk/tokenspring.{mjs,py}` | 零依赖 Node ESM / Python 客户端（可直接复制到任意项目或通过本地路径引入） |
| `scripts/tokenspring_cli.py` | 全局 CLI 主程序（通过 `bash scripts/install_cli.sh` 安装至 `~/.local/bin/tokenspring`，支持 `status`/`ask`/`batch`/`review`/`models`/`llms`） |
| `radar_bridge.py` | 可选免费羊毛雷达桥接（缺省优雅降级）、后台定时自动扫描与一键生成 `providers/custom.d/radar-*.json` |
| `discovery_engine.py` / `scripts/free_model_hunter.py` | 持续免费模型与免 Key 渠道自动发掘引擎（汇聚 90+ 实测免费源、已接入渠道新模型安全探活入池、免 Key 渠道自动入池、国内/海外高值机会榜、`GET /api/discovery/status`、`POST /api/discovery/run`、每日定时任务 `com.tokenspring.free-model-hunter`） |
| `sniffer_engine.py` | 三轨实时免费 Token 嗅探引擎（快轨官方接口 + AI 编辑器/IDE 官网轨 + 社区轨，ETag 304 零耗巡检、SSE 实时推送、免 Key 渠道质检自动入池、高置信编辑器免费额度自动并入 Agent 池） |
| `agent_quotas.py` | 本机 AI Agent / IDE / CLI 免费额度只读探测与管理（Antigravity / Qoder / Cursor / OpenCode / Copilot 等，与 API 池自动去重防重复计量，并入顶部总额） |
| `analytics_engine.py` | 调用与下载统计及脱敏导出引擎（`today / 7d / 30d / all` 调用与 Token 聚合、GitHub Releases + 本机导出下载计数、UTF-8 BOM CSV / JSON / Markdown 一键导出） |
| `providers/custom.d/` | **热插拔扩展目录**：放入 `*.json` 即可接入新供应商/新渠道，无需改核心代码 |
| `recipes/providers.json` | 登录与领 Key 配方唯一事实源；修改后运行 `python3 scripts/sync_recipes.py` 一键同步到扩展与 Skill |
| `app.html` / `index.html` | 独立 Web 控制台（额度卡片、同页领 Key、批量跑数、AI 一键接入、充值与预算护栏） |
| `chrome-extension/` | Chrome MV3 侧边栏扩展（切页不跳走、后台静默发码、一键全自动收割已登录平台） |
| `nsh-app/` | 基于 Native Shell (NSH) 底座的原生跨端桌面端（AppKit / Win32 / GTK / Android / Web，原生系统托盘 + 开机自启 + 4 Tab 工作台，`bash nsh-app/package.sh` 一键打包 macOS `.app` 与 Windows `.exe/.zip`） |
| `macos-app/` | 早期原生 SwiftUI 菜单栏 + 置顶浮窗应用（`bash macos-app/build.sh` 编译安装至 `/Applications/算力泉.app`） |
| `skill/tokenspring-key-claim/` | 配套 Agent Skill（同步安装在 `~/.agents/skills/tokenspring-key-claim/`） |
| `scripts/benchmark_gateways.py` | 无外部抖动的 Python vs Rust 网关同机压测脚本（吞吐 / p50 / p99 / SSE TTFT / 内存 / 冷启动） |
| `pyproject.toml` / `Dockerfile` / `docker-compose.yml` | `uvx`/`pipx`、Docker、Win/Mac/Linux 一键安装与 GitHub Actions 多平台 CI/Release 打包配置 |
| `tests/test_core.py` | 核心单测（前缀识别、纯免费安全隔离、CORS/CSRF 守卫、`0600` 权限与缓存隔离、Keep-Alive 连接池、战报卡片脱敏、配方同步一致性、插件渠道加载） |
| `scripts/verify_e2e.py` | 一键真机端到端回归脚本（健康检查、网关轮询、`/llms.txt` 验证） |
| `data/` | **运行时数据（已 gitignore）**：`pool.json`、`settings.json`、`request-logs.jsonl`、`batch-jobs/` |

---

## 2. 扩充新供应商 / 新渠道的标准流程

1. **接入新推理渠道**：
   - 通用 OpenAI 兼容渠道：直接把配置放进 `providers/custom.d/<provider>.json`（参考 `example-provider.json.sample`），若属国内直连同步将域名加入 `gateway_engine.py` 的 `DIRECT_CN_HOSTS`。
   - 需专用余额接口或 Key 前缀自动识别：在 `balance_checker.py` 补 `_check_<provider>_balance()` 与 `detect_provider_from_key()`。
2. **接入自动登录领 Key 配方**：
   - 编辑唯一事实源 `recipes/providers.json` → 执行 `python3 scripts/sync_recipes.py` → 在 Chrome 扩展页点 `↻` 生效。
3. **验证门禁**：
   - 跑单测：`python3 -m unittest discover -s tests -v`
   - 跑实测：`python3 scripts/verify_e2e.py`

---

## 3. 安全红线（不可违背）

- **严禁提交密钥**：`data/`、`.env`、`*.log`、`recordings/` 均在 `.gitignore`；任何日志、API 返回、终端输出严禁打印明文 API Key。
- **严禁绕过人机验证**：遇到滑块、点选（如易盾 `.yidun_popup`）、Turnstile、hCaptcha、reCAPTCHA 时必须立即暂停交由用户亲自完成。
- **严禁误花用户余额**：`auto:free` 必须严格拒绝 `freeTier: false` 的纯付费渠道；任何充值操作只能打开官方收银台由用户本人扫码确认，禁止代填或代提交支付。
- **严禁关闭用户标签页**：浏览器自动化只允许关闭自己创建的临时后台页。

---

## 4. 视觉与设计语言红线（严格对齐 WodeApp 主站 `wodeapp.cn`）

- **全端唯一配色与构图体系**：本机控制台（`app.html`）、公开展示站（`runtime-web/`）、Chrome 侧边栏（`chrome-extension/`）、桌面端（`nsh-app/`）、图标与战报 SVG 必须**严格对齐 WodeApp 主站（`https://wodeapp.cn`）视觉精髓**：
  - **暗色（默认，对齐主站）**：曜石黑 + 24K 鎏金（`#050507` 极黑底 + 顶部暖金径向极光 / `linear-gradient(155deg, #12141e, #0b0d14)` 卡片 + 顶边细高光 / `#ffffff` 主字 / `#ffd978` 24K 金主色 / `#93c5fd` 天蓝辅色 / 流光金胶囊主按钮 `linear-gradient(135deg, #fff5d6, #ffd978 60%, #e5af43)`）
  - **亮色（可切换）**：暖羊皮纸 + 琥珀深金（`#f5f3ec` 底 / `#fcfaf6` 卡片 / `#171614` 墨字 / `#9a6608` 深金主色 / `#2b5486` 石板蓝辅色）
  - **结构精髓**：通栏 58px 极细底边顶栏（零重叠）+ 左右双栏 Hero（左大号渐变主数字 + 流光金胶囊 CTA，右金边黑曜终端对接舱）+ 极简大数字封面卡（去掉冗余塑料框与按钮堆叠）。
- **严禁回退绿色 / 彩虹色**：禁止使用已废弃的 `jade` / 松烟翠 / 全绿（`#0a684a` / `#0e7c59` / `#34d399`）或多色配色切换点。
- **简洁无冗余**：最顶部常驻总免费额度，按 Token 池与按次池分开展示，低频扩充区默认折叠。

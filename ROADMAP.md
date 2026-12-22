# TokenSpring 算力泉 — 重点项目架构演进路线图

随着接入供应商、多账号池、模型协议与下游调用方持续增长，TokenSpring 按三个阶段从「本机免费池网关」演进为「多供应商全协议 AI API 中枢」。

---

## P0 — 多供应商与多渠道标准化（当前基座）

- [x] 独立代码仓与常驻服务解耦（`wodeapp/projects/tokenspring`，独立 `.git` 仓 + `com.tokenspring.gateway`）
- [x] 插件化供应商注册机制（`providers/custom.d/*.json` 热插拔）
- [x] 单一配方事实源与同步工具（`recipes/providers.json` → `scripts/sync_recipes.py`）
- [x] 400/404 过期模型自动拉 `/models` 自愈 + 后台定时巡检
- [x] 多端入口齐备（Web 控制台 / Chrome MV3 侧边栏 / macOS 菜单栏 App / OpenCode CLI）
- [ ] **渠道级适配器接口拆分 (`adapters/`)**：将各供应商的余额查询、模型发现、限流头解析 (`x-ratelimit-*`)、Token 计价独立为单文件适配器，支撑 30+ 供应商低成本维护
- [ ] **同厂商多账号分组与权重调度**：支持同一平台挂多个免费号/付费号按剩余额度、RPM 窗口与实时 P95 延迟动态加权路由

## P1 — 全协议转换、精细配额与可观测性

- [x] 多协议统一入口：
  - OpenAI `/v1/chat/completions`（完整透传 `tools` / `tool_choice` / `response_format`）
  - Anthropic `/v1/messages`（已支持非流式与真流式 SSE，Claude Code 可直连 `ANTHROPIC_BASE_URL=http://127.0.0.1:8789`）
- [x] **真流式透传（True Streaming Proxy）**：直接透传上游 SSE chunk，降低首字延迟（TTFT），完整支持 `tool_calls` 与 `reasoning_content` 流式输出
- [ ] **下游应用子 Key 与配额隔离**：为不同项目 / Agent / CLI 颁发独立虚拟 Key（如 `ts_app_wodeapp`、`ts_app_opencode`），支持按应用限速、按日预算、强制只走纯免费或指定渠道组
- [ ] **全链路观测与成本账本**：SQLite 替代 JSONL 日志，按天/渠道/模型/应用统计成功率、TTFT、节省费用与真实付费消耗

## P2 — 分布式中枢与生态联动

- [ ] **局域网 / Mac mini 共享算力中枢模式**：支持局域网鉴权、多机共享同一号池与故障转移
- [x] **渠道健康告警与 Webhook**：硬失效（401/402/403）指数退避巡检、模型自愈、免费额度不足、日预算触顶时推送去重 macOS 通知与飞书/企微/钉钉 Webhook
- [x] **全网免费额度雷达自动巡检与一键渠道草稿**：后台定时刷新雷达并支持 `POST /api/radar/draft` 自动生成 `providers/custom.d/radar-*.json` 热插拔渠道

import {
  Clipboard,
  Scroll,
  Text,
  View,
  cleanup,
  computed,
  effect,
  mount,
  openUrl,
  signal,
  windowSize,
} from "nsh";
import { Input } from "nsh/base";
import { Application, Tray, currentWindow, isAvailable as isDesktop } from "nsh/desktop";
import {
  DEFAULT_GATEWAY_URL,
  getGatewayUrl,
  loadGatewaySnapshot,
  probeAccount,
  quickAuthorizeKey,
  refreshAllBalances,
  restoreGatewayUrl,
  sendTestChat,
  setGatewayUrl,
  type AccountItem,
  type ChatResult,
  type GatewaySnapshot,
} from "./api";

type TabId = "pool" | "models" | "chat" | "savings";
type ModelFilter = "all" | "S" | "A" | "cn";

const ROUTES = [
  { id: "auto:free", label: "auto:free", hint: "纯免费智能切号" },
  { id: "auto:strong", label: "auto:strong", hint: "仅 S 级旗舰" },
  { id: "auto:agent", label: "auto:agent", hint: "强工具调用池" },
  { id: "auto:cn-free", label: "auto:cn-free", hint: "国内直连免代理" },
];

function formatCompact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 10_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

function tierBadgeClass(tier: string): string {
  const t = (tier || "A").toUpperCase();
  if (t === "S") return "bg-amber-500/15 border-amber-500/40";
  if (t === "A") return "bg-emerald-500/15 border-emerald-500/40";
  return "bg-secondary border-border";
}

function tierTextClass(tier: string): string {
  const t = (tier || "A").toUpperCase();
  if (t === "S") return "text-amber-600 dark:text-amber-300";
  if (t === "A") return "text-emerald-700 dark:text-emerald-300";
  return "text-muted-foreground";
}

function statusMeta(acc: AccountItem): { label: string; dot: string } {
  const st = (acc.effectiveStatus || acc.lastStatus || "untested").toLowerCase();
  if (st === "healthy") return { label: "在线", dot: "bg-emerald-500" };
  if (st === "cooldown") return { label: `冷却 ${acc.cooldownRemainingSec || 0}s`, dot: "bg-amber-500" };
  if (st === "error") return { label: "异常", dot: "bg-red-500" };
  return { label: "待测", dot: "bg-slate-400" };
}

export function App() {
  const tab = signal<TabId>("pool");
  const snapshot = signal<GatewaySnapshot | null>(null);
  const loading = signal(true);
  const refreshing = signal(false);
  const probingId = signal("");
  const toast = signal("");

  // Quick add key panel
  const showAddKey = signal(false);
  const keyInput = signal("");
  const aliasInput = signal("");
  const addingKey = signal(false);

  // Model catalog filter
  const modelFilter = signal<ModelFilter>("all");
  const modelSearch = signal("");

  // Live chat tester
  const chatRoute = signal("auto:free");
  const chatPrompt = signal("用一句话介绍算力泉 TokenSpring");
  const chatSending = signal(false);
  const chatHistory = signal<Array<{ prompt: string; route: string; result: ChatResult }>>([]);

  // Settings
  const urlInput = signal(getGatewayUrl());
  const launchAtLogin = signal(false);

  const isCompact = computed(() => windowSize().width < 780);

  let toastTimer: ReturnType<typeof setTimeout> | null = null;
  function showToast(msg: string) {
    toast.set(msg);
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.set(""), 2600);
  }

  async function copy(text: string, label: string) {
    try {
      await Clipboard.writeText(text);
      showToast(`已复制${label}`);
    } catch {
      showToast(`复制失败：${label}`);
    }
  }

  async function openExternal(url: string) {
    try {
      await openUrl(url);
    } catch {
      await copy(url, "链接");
    }
  }

  async function refreshState(silent = false) {
    if (!silent) loading.set(true);
    const snap = await loadGatewaySnapshot();
    snapshot.set(snap);
    loading.set(false);
  }

  async function handleRefreshBalances() {
    if (refreshing()) return;
    refreshing.set(true);
    showToast("正在核验各免费通道真实余额…");
    try {
      const res = await refreshAllBalances();
      await refreshState(true);
      showToast(`已刷新：${res.available ?? 0}/${res.checked ?? 0} 家可用`);
    } catch (e: any) {
      await refreshState(true);
      showToast(String(e?.message || "已刷新本地状态"));
    } finally {
      refreshing.set(false);
    }
  }

  async function handleProbe(acc: AccountItem) {
    if (probingId()) return;
    probingId.set(acc.id);
    try {
      const res = await probeAccount(acc.id);
      await refreshState(true);
      showToast(res.ok ? `${acc.alias} 正常 (${res.latencyMs || 0}ms)` : `${acc.alias}：${res.error || "探活失败"}`);
    } catch (e: any) {
      showToast(`探活失败：${e?.message || "请确认后端版本"}`);
    } finally {
      probingId.set("");
    }
  }

  async function handleQuickAddKey() {
    const k = keyInput().trim();
    if (!k || addingKey()) return;
    addingKey.set(true);
    try {
      const res = await quickAuthorizeKey(k, aliasInput());
      if (res.ok) {
        keyInput.set("");
        aliasInput.set("");
        showAddKey.set(false);
        await refreshState(true);
        showToast(`已入池：${res.providerName || "新免费通道"}`);
      } else {
        showToast(res.error || "授权失败");
      }
    } catch (e: any) {
      showToast(`入池失败：${e?.message || "请确认本地服务在线"}`);
    } finally {
      addingKey.set(false);
    }
  }

  async function handleSendChat() {
    const p = chatPrompt().trim();
    if (!p || chatSending()) return;
    chatSending.set(true);
    const route = chatRoute();
    const res = await sendTestChat(route, p);
    chatHistory.update((arr) => [{ prompt: p, route, result: res }, ...arr.slice(0, 9)]);
    chatSending.set(false);
    if (res.ok) {
      showToast(`命中 ${res.provider} · ${res.model} (${res.latencyMs}ms)`);
      refreshState(true);
    } else {
      showToast(`调用失败：${res.error || "未知错误"}`);
    }
  }

  async function handleToggleLaunchAtLogin() {
    if (!isDesktop) return;
    const next = !launchAtLogin();
    try {
      await Application.setLaunchAtLogin(next);
      launchAtLogin.set(next);
      showToast(next ? "已开启开机自启" : "已关闭开机自启");
    } catch {
      showToast("打包为独立应用后可设置开机自启");
    }
  }

  // Desktop lifecycle: keep alive in Menu Bar / System Tray when window closes
  if (isDesktop) {
    try {
      Application.setQuitMode("explicit");
      Application.launchAtLogin()
        .then((v) => launchAtLogin.set(Boolean(v)))
        .catch(() => {});
      const offReopen = Application.on("reopen", () => {
        try {
          currentWindow().focus();
        } catch {
          // ignore
        }
      });
      cleanup(() => offReopen());
    } catch {
      // ignore in headless test
    }
  }

  // Native System Tray (macOS Menu Bar / Windows Notification Area / Linux AppIndicator)
  effect(() => {
    if (!isDesktop) return;
    const snap = snapshot();
    const online = Boolean(snap?.online);
    const live = snap?.summary?.healthyAccounts ?? 0;
    const rem = snap?.summary?.remainingCapacity ?? 0;
    const engineTag = snap?.engine === "rust-axum" ? "Rust" : "Python";
    const base = getGatewayUrl();
    const claudeCmd = `ANTHROPIC_BASE_URL="${base}" ANTHROPIC_API_KEY="sk-tokenspring-local" claude --model auto:agent`;
    try {
      Tray.set({
        tooltip: online
          ? `算力泉 (${engineTag}) · ${live} 家在线 · 今日余 ${formatCompact(rem)} 次`
          : "算力泉 TokenSpring · 本地网关未启动",
        title: online
          ? [{ text: `算力泉 ${live}家·余${formatCompact(rem)}` }]
          : [{ text: "算力泉 · 离线" }],
        menu: [
          {
            label: online
              ? `网关运行中 (${engineTag}) · 今日余 ${rem.toLocaleString()} 次`
              : "本地网关离线（点击打开窗口查看启动命令）",
            disabled: true,
          },
          { type: "separator" },
          { label: `复制 Base URL (${base}/v1)`, onSelect: () => void copy(`${base}/v1`, " Base URL") },
          { label: "复制 Claude Code 免费命令", onSelect: () => void copy(claudeCmd, " Claude Code 命令") },
          {
            label: "复制实时说明书给 AI",
            onSelect: () => void copy(snap?.copyPromptForAi || `${base}/llms.txt`, " AI 说明书"),
          },
          { type: "separator" },
          { label: "刷新真实余额", onSelect: () => void handleRefreshBalances() },
          { label: "在浏览器打开完整控制台", onSelect: () => void openExternal(`${base}/`) },
          {
            label: "显示主窗口",
            onSelect: () => {
              try {
                currentWindow().focus();
              } catch {
                // ignore
              }
            },
          },
          { type: "separator" },
          { label: "退出算力泉", onSelect: () => Application.quit() },
        ],
      });
    } catch {
      // ignore in headless test
    }
  });

  // Boot & periodic background refresh
  restoreGatewayUrl().then((u) => {
    urlInput.set(u);
    refreshState(false);
  });
  const timer = setInterval(() => {
    refreshState(true);
  }, 30_000);
  cleanup(() => clearInterval(timer));

  // Derived flattened model directory
  const filteredModels = computed(() => {
    const snap = snapshot();
    const f = modelFilter();
    const q = modelSearch().trim().toLowerCase();
    const rows: Array<{
      key: string;
      providerId: string;
      providerName: string;
      modelId: string;
      callId: string;
      tier: string;
      cnDirect: boolean;
      latencyMs: number;
    }> = [];
    for (const acc of snap?.accounts || []) {
      if (!acc.enabled) continue;
      const mq = acc.modelsWithQuality && acc.modelsWithQuality.length > 0
        ? acc.modelsWithQuality
        : (acc.models || [acc.defaultModel]).map((id) => ({
            id,
            tier: acc.qualityTier || "A",
            blocked: false,
          }));
      for (const m of mq) {
        if (m.blocked || m.tier === "BLOCK") continue;
        if (f === "S" && m.tier !== "S") continue;
        if (f === "A" && m.tier !== "A") continue;
        if (f === "cn" && !acc.cnDirect) continue;
        const callId = `${acc.providerId}::${m.id}`;
        if (q && !callId.toLowerCase().includes(q) && !(acc.providerName || acc.alias).toLowerCase().includes(q)) {
          continue;
        }
        rows.push({
          key: `${acc.id}_${m.id}`,
          providerId: acc.providerId,
          providerName: acc.providerName || acc.alias,
          modelId: m.id,
          callId,
          tier: m.tier || "A",
          cnDirect: Boolean(acc.cnDirect),
          latencyMs: acc.ewmaLatencyMs || acc.lastLatencyMs || 0,
        });
      }
    }
    return rows.slice(0, 80);
  });

  const navItems: Array<{ id: TabId; label: string; short: string }> = [
    { id: "pool", label: "算力池", short: "算力池" },
    { id: "models", label: "免费模型", short: "模型" },
    { id: "chat", label: "极速试调", short: "试调" },
    { id: "savings", label: "战报与设置", short: "战报" },
  ];

  const baseUrl = computed(() => `${getGatewayUrl()}/v1`);
  const claudeCmd = computed(
    () => `ANTHROPIC_BASE_URL="${getGatewayUrl()}" ANTHROPIC_API_KEY="sk-tokenspring-local" claude --model auto:agent`,
  );

  return (
    <View class="flex-1 bg-background pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)]">
      {/* Main container: sidebar on desktop, vertical stack on compact */}
      <View class={isCompact() ? "flex-1 flex-col" : "flex-1 flex-row"}>
        {/* Desktop Sidebar */}
        {!isCompact() && (
          <View class="w-[228px] border-r border-border bg-card p-4 gap-3 justify-between">
            <View class="gap-4">
              {/* Brand header */}
              <View class="gap-1 px-1">
                <View class="flex-row items-center gap-2">
                  <View class="w-7 h-7 rounded-lg bg-primary items-center justify-center">
                    <Text class="text-sm font-bold text-primary-foreground">泉</Text>
                  </View>
                  <View>
                    <Text class="text-base font-bold text-foreground">算力泉 TokenSpring</Text>
                    <Text class="text-[11px] text-muted-foreground">NSH 原生跨端桌面</Text>
                  </View>
                </View>
                <View class="mt-2 flex-row items-center gap-1.5 rounded-lg bg-secondary px-2.5 py-1.5">
                  <View
                    class={`w-2 h-2 rounded-full ${
                      snapshot()?.online ? "bg-emerald-500" : "bg-amber-500"
                    }`}
                  />
                  <Text class="text-xs font-medium text-secondary-foreground">
                    {snapshot()?.online
                      ? snapshot()?.engine === "rust-axum"
                        ? "Rust 引擎运行中"
                        : "Python 网关运行中"
                      : "网关待启动"}
                  </Text>
                </View>
              </View>

              {/* Nav tabs */}
              <View class="gap-1">
                {navItems.map((item) => {
                  const active = tab() === item.id;
                  return (
                    <View
                      role="tab"
                      onPress={() => tab.set(item.id)}
                      class={`rounded-(--radius) px-3 py-2.5 ${
                        active ? "bg-accent" : "hover:bg-secondary/70"
                      }`}
                    >
                      <Text
                        class={`text-sm font-semibold ${
                          active ? "text-accent-foreground" : "text-foreground"
                        }`}
                      >
                        {item.label}
                      </Text>
                    </View>
                  );
                })}
              </View>
            </View>

            {/* Quick copy footer */}
            <View class="gap-2 border-t border-border pt-3">
              <View
                role="button"
                onPress={() => void copy(baseUrl(), " Base URL")}
                class="rounded-(--radius) bg-secondary px-3 py-2 active:opacity-80"
              >
                <Text class="text-[11px] text-muted-foreground">本地统一接口（点按复制）</Text>
                <Text class="text-xs font-semibold text-foreground">{baseUrl().replace(/^https?:\/\//, "")}</Text>
              </View>
              <View
                role="button"
                onPress={() => void openExternal(`${getGatewayUrl()}/`)}
                class="rounded-(--radius) border border-border px-3 py-2 items-center active:opacity-80"
              >
                <Text class="text-xs font-medium text-foreground">打开完整 Web 控制台 ↗</Text>
              </View>
            </View>
          </View>
        )}

        {/* Right / Main Content Area */}
        <View class="flex-1 flex-col">
          {/* Top Header Bar */}
          <View class="flex-row items-center justify-between border-b border-border bg-card px-5 py-3">
            <View class="gap-0.5">
              <Text class="text-lg font-bold text-foreground">
                {tab() === "pool"
                  ? "本地免费算力池"
                  : tab() === "models"
                    ? "免费模型全景图鉴"
                    : tab() === "chat"
                      ? "多通道极速试调台"
                      : "省钱战报与原生设置"}
              </Text>
              <Text class="text-xs text-muted-foreground">
                OpenAI + Anthropic + MCP 三合一 · auto:free 严格 0 元
              </Text>
            </View>

            <View class="flex-row items-center gap-2">
              <View
                role="button"
                onPress={() => void copy(claudeCmd(), " Claude Code 命令")}
                class="rounded-(--radius) bg-accent px-3 py-1.5 active:opacity-80"
              >
                <Text class="text-xs font-semibold text-accent-foreground">复制 Claude 命令</Text>
              </View>
              <View
                role="button"
                onPress={() => void handleRefreshBalances()}
                class="rounded-(--radius) bg-primary px-3 py-1.5 active:opacity-85"
              >
                <Text class="text-xs font-semibold text-primary-foreground">
                  {refreshing() ? "刷新中…" : "刷新余额"}
                </Text>
              </View>
            </View>
          </View>

          {/* Toast Banner */}
          {toast() ? (
            <View class="bg-accent border-b border-border px-5 py-2">
              <Text class="text-xs font-medium text-accent-foreground">{toast()}</Text>
            </View>
          ) : null}

          {/* Scrollable Tab Body */}
          <Scroll class="flex-1 p-5">
            {/* Offline Onboarding Banner */}
            {snapshot() && !snapshot()?.online ? (
              <View class="mb-4 rounded-(--radius) border border-amber-500/40 bg-card p-4 gap-3">
                <Text class="text-sm font-bold text-foreground">
                  未检测到本地网关（{getGatewayUrl()}）
                </Text>
                <Text class="text-xs text-muted-foreground">
                  先用下面任意一行命令启动算力泉网关（支持 4.7 MB Rust 单文件或零依赖 Python），然后点「重新检测连接」：
                </Text>
                <View class="gap-2">
                  <View
                    role="button"
                    onPress={() => void copy("./rust-gateway/target/release/tokenspring-gateway --port 8789", " Rust 启动命令")}
                    class="rounded-lg bg-secondary px-3 py-2"
                  >
                    <Text class="text-xs font-semibold text-foreground">Rust 单文件：tokenspring-gateway --port 8789</Text>
                  </View>
                  <View
                    role="button"
                    onPress={() => void copy("python3 serve.py --host 127.0.0.1 --port 8789", " Python 启动命令")}
                    class="rounded-lg bg-secondary px-3 py-2"
                  >
                    <Text class="text-xs font-semibold text-foreground">Python 零依赖：python3 serve.py --port 8789</Text>
                  </View>
                </View>
                <View class="flex-row gap-2">
                  <View
                    role="button"
                    onPress={() => void refreshState(false)}
                    class="rounded-(--radius) bg-primary px-4 py-2"
                  >
                    <Text class="text-xs font-semibold text-primary-foreground">重新检测连接</Text>
                  </View>
                </View>
              </View>
            ) : null}

            {/* ================= TAB 1: POOL ================= */}
            {tab() === "pool" && (
              <View class="gap-4">
                {/* KPI Grid */}
                <View class="flex-row flex-wrap gap-3">
                  <View class="flex-1 min-w-[140px] rounded-(--radius) border border-border bg-card p-4 gap-1">
                    <Text class="text-xs text-muted-foreground">已连通免费通道</Text>
                    <Text class="text-2xl font-bold text-foreground">
                      {snapshot()?.summary.inPoolAccounts ?? 0} 家
                    </Text>
                    <Text class="text-[11px] text-muted-foreground">
                      健康 {snapshot()?.summary.healthyAccounts ?? 0} · 覆盖 {snapshot()?.summary.providersCovered ?? 0} 平台
                    </Text>
                  </View>
                  <View class="flex-1 min-w-[140px] rounded-(--radius) border border-border bg-card p-4 gap-1">
                    <Text class="text-xs text-muted-foreground">今日剩余免费额度</Text>
                    <Text class="text-2xl font-bold text-primary">
                      {formatCompact(snapshot()?.summary.remainingCapacity ?? 0)} 次
                    </Text>
                    <Text class="text-[11px] text-muted-foreground">
                      今日已用 {snapshot()?.summary.callsToday ?? 0} 次
                    </Text>
                  </View>
                  <View class="flex-1 min-w-[140px] rounded-(--radius) border border-border bg-card p-4 gap-1">
                    <Text class="text-xs text-muted-foreground">数据面引擎</Text>
                    <Text class="text-2xl font-bold text-foreground">
                      {snapshot()?.engine === "rust-axum"
                        ? "Rust"
                        : snapshot()?.online
                          ? "Python"
                          : "离线"}
                    </Text>
                    <Text class="text-[11px] text-muted-foreground">
                      {snapshot()?.engine === "rust-axum" ? "HTTP/2 零拷贝 SSE" : "Keep-Alive 连接池"}
                    </Text>
                  </View>
                </View>

                {/* Quick Actions Strip */}
                <View class="flex-row flex-wrap gap-2">
                  <View
                    role="button"
                    onPress={() => showAddKey.update((v) => !v)}
                    class="rounded-(--radius) bg-primary px-3.5 py-2 active:opacity-85"
                  >
                    <Text class="text-xs font-semibold text-primary-foreground">
                      {showAddKey() ? "收起粘 Key 面板" : "+ 快速粘 Key 入池"}
                    </Text>
                  </View>
                  <View
                    role="button"
                    onPress={() => void copy(baseUrl(), " OpenAI Base URL")}
                    class="rounded-(--radius) border border-border bg-card px-3.5 py-2 active:opacity-80"
                  >
                    <Text class="text-xs font-semibold text-foreground">复制 /v1 地址</Text>
                  </View>
                  <View
                    role="button"
                    onPress={() =>
                      void copy(snapshot()?.copyPromptForAi || `${getGatewayUrl()}/llms.txt`, " AI 说明书")
                    }
                    class="rounded-(--radius) border border-border bg-card px-3.5 py-2 active:opacity-80"
                  >
                    <Text class="text-xs font-semibold text-foreground">复制给 AI Agent</Text>
                  </View>
                  <View
                    role="button"
                    onPress={() => tab.set("chat")}
                    class="rounded-(--radius) border border-border bg-card px-3.5 py-2 active:opacity-80"
                  >
                    <Text class="text-xs font-semibold text-foreground">去试调对话 →</Text>
                  </View>
                </View>

                {/* Inline Quick Key Authorization */}
                {showAddKey() && (
                  <View class="rounded-(--radius) border border-primary/40 bg-card p-4 gap-3">
                    <Text class="text-sm font-bold text-foreground">
                      粘贴 API Key（自动识别魔搭 / NIM / Groq / OpenRouter / Gemini / 智谱等前缀）
                    </Text>
                    <Input
                      value={keyInput()}
                      masked
                      placeholder="粘贴 API Key，例如 sk-or-v1-... / nvapi-... / gsk_... / ms-..."
                      onChange={(e) => keyInput.set(e.value)}
                      class="rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground"
                    />
                    <Input
                      value={aliasInput()}
                      placeholder="可选备注名（留空自动命名）"
                      onChange={(e) => aliasInput.set(e.value)}
                      class="rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground"
                    />
                    <View class="flex-row gap-2">
                      <View
                        role="button"
                        onPress={() => void handleQuickAddKey()}
                        class="rounded-(--radius) bg-primary px-4 py-2"
                      >
                        <Text class="text-xs font-semibold text-primary-foreground">
                          {addingKey() ? "探活入池中…" : "确认测速并入池"}
                        </Text>
                      </View>
                      <View
                        role="button"
                        onPress={() => showAddKey.set(false)}
                        class="rounded-(--radius) bg-secondary px-4 py-2"
                      >
                        <Text class="text-xs font-semibold text-secondary-foreground">取消</Text>
                      </View>
                    </View>
                  </View>
                )}

                {/* Channel Cards */}
                <View class="gap-2.5">
                  <Text class="text-sm font-bold text-foreground">
                    已接入通道（{(snapshot()?.accounts || []).length}）
                  </Text>
                  {(snapshot()?.accounts || []).length === 0 ? (
                    <View class="rounded-(--radius) border border-border bg-card p-5 gap-1">
                      <Text class="text-sm font-semibold text-foreground">
                        {loading() ? "正在读取本地算力池…" : "暂无已接入账号"}
                      </Text>
                      <Text class="text-xs text-muted-foreground">
                        点上方「+ 快速粘 Key 入池」，或在网页端启用内置免 Key 通道（Kilo Code / OVHcloud）即可零成本起跑。
                      </Text>
                    </View>
                  ) : (
                    (snapshot()?.accounts || []).map((acc) => {
                      const sm = statusMeta(acc);
                      const tier = (acc.qualityTier || "A").toUpperCase();
                      const rem = acc.remainingToday ?? Math.max(0, (acc.dailyLimit || 0) - (acc.usedToday || 0));
                      const lat = acc.ewmaLatencyMs || acc.lastLatencyMs || 0;
                      return (
                        <View
                          class="rounded-(--radius) border border-border bg-card p-3.5 gap-2"
                        >
                          <View class="flex-row items-center justify-between gap-2">
                            <View class="flex-row items-center gap-2 flex-1">
                              <View class={`w-2 h-2 rounded-full ${sm.dot}`} />
                              <Text class="text-sm font-bold text-foreground">
                                {acc.alias || acc.providerName || acc.providerId}
                              </Text>
                              <View class={`rounded-md border px-1.5 py-0.5 ${tierBadgeClass(tier)}`}>
                                <Text class={`text-[11px] font-bold ${tierTextClass(tier)}`}>
                                  {tier} 级
                                </Text>
                              </View>
                              {acc.cnDirect ? (
                                <View class="rounded-md bg-secondary px-1.5 py-0.5">
                                  <Text class="text-[11px] text-secondary-foreground">国内直连</Text>
                                </View>
                              ) : null}
                            </View>
                            <View class="flex-row items-center gap-2">
                              <Text class="text-xs text-muted-foreground">
                                {sm.label}{lat > 0 ? ` · ${lat}ms` : ""}
                              </Text>
                              <View
                                role="button"
                                onPress={() => void handleProbe(acc)}
                                class="rounded-lg bg-secondary px-2.5 py-1 active:opacity-80"
                              >
                                <Text class="text-[11px] font-semibold text-secondary-foreground">
                                  {probingId() === acc.id ? "测速中…" : "探活"}
                                </Text>
                              </View>
                            </View>
                          </View>

                          <View class="flex-row items-center justify-between gap-2">
                            <Text class="text-xs text-muted-foreground">
                              主力模型：{acc.defaultModel}
                            </Text>
                            <Text class="text-xs font-medium text-foreground">
                              {acc.balanceInfo?.headline || `今日约剩 ${formatCompact(rem)} / ${formatCompact(acc.dailyLimit || 0)} 次`}
                            </Text>
                          </View>
                        </View>
                      );
                    })
                  )}
                </View>
              </View>
            )}

            {/* ================= TAB 2: MODELS ================= */}
            {tab() === "models" && (
              <View class="gap-4">
                <View class="flex-row flex-wrap items-center gap-2">
                  {(
                    [
                      { id: "all", label: "全部模型" },
                      { id: "S", label: "S 级旗舰" },
                      { id: "A", label: "A 级主力" },
                      { id: "cn", label: "国内直连" },
                    ] as const
                  ).map((f) => {
                    const on = modelFilter() === f.id;
                    return (
                      <View
                        role="button"
                        onPress={() => modelFilter.set(f.id)}
                        class={`rounded-(--radius) px-3 py-1.5 ${
                          on ? "bg-primary" : "bg-card border border-border"
                        }`}
                      >
                        <Text
                          class={`text-xs font-semibold ${
                            on ? "text-primary-foreground" : "text-foreground"
                          }`}
                        >
                          {f.label}
                        </Text>
                      </View>
                    );
                  })}
                </View>

                <Input
                  value={modelSearch()}
                  placeholder="搜索模型名或平台（如 DeepSeek / Qwen / Gemini / Groq）"
                  onChange={(e) => modelSearch.set(e.value)}
                  class="rounded-(--radius) border border-border bg-card px-3.5 py-2.5 text-sm text-foreground"
                />

                <View class="gap-2">
                  <Text class="text-xs text-muted-foreground">
                    共匹配 {filteredModels().length} 个可用免费模型（点击任意卡片复制精确调用名）
                  </Text>
                  {filteredModels().length === 0 ? (
                    <View class="rounded-(--radius) border border-border bg-card p-5">
                      <Text class="text-xs text-muted-foreground">
                        当前筛选暂无模型，请先接入免费通道或清空搜索关键词。
                      </Text>
                    </View>
                  ) : (
                    filteredModels().map((item) => (
                      <View
                        role="button"
                        onPress={() => void copy(item.callId, ` ${item.callId}`)}
                        class="rounded-(--radius) border border-border bg-card p-3.5 flex-row items-center justify-between gap-3 active:opacity-80"
                      >
                        <View class="gap-0.5 flex-1">
                          <View class="flex-row items-center gap-2">
                            <Text class="text-sm font-bold text-foreground">{item.modelId}</Text>
                            <View class={`rounded border px-1.5 py-0.5 ${tierBadgeClass(item.tier)}`}>
                              <Text class={`text-[10px] font-bold ${tierTextClass(item.tier)}`}>
                                {item.tier}
                              </Text>
                            </View>
                          </View>
                          <Text class="text-xs text-muted-foreground">
                            {item.providerName} · 调用名：{item.callId}
                          </Text>
                        </View>
                        <View class="rounded-lg bg-accent px-2.5 py-1">
                          <Text class="text-xs font-semibold text-accent-foreground">复制</Text>
                        </View>
                      </View>
                    ))
                  )}
                </View>
              </View>
            )}

            {/* ================= TAB 3: LIVE CHAT ================= */}
            {tab() === "chat" && (
              <View class="gap-4">
                <View class="flex-row flex-wrap gap-2">
                  {ROUTES.map((r) => {
                    const on = chatRoute() === r.id;
                    return (
                      <View
                        role="button"
                        onPress={() => chatRoute.set(r.id)}
                        class={`rounded-(--radius) px-3 py-2 border ${
                          on ? "bg-primary border-primary" : "bg-card border-border"
                        }`}
                      >
                        <Text
                          class={`text-xs font-bold ${
                            on ? "text-primary-foreground" : "text-foreground"
                          }`}
                        >
                          {r.label}
                        </Text>
                        <Text
                          class={`text-[10px] ${
                            on ? "text-primary-foreground/80" : "text-muted-foreground"
                          }`}
                        >
                          {r.hint}
                        </Text>
                      </View>
                    );
                  })}
                </View>

                <View class="rounded-(--radius) border border-border bg-card p-4 gap-3">
                  <Input
                    value={chatPrompt()}
                    multiline
                    placeholder="输入任意测试提示词，直接通过本地免费池试调…"
                    onChange={(e) => chatPrompt.set(e.value)}
                    class="min-h-[72px] rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground"
                  />
                  <View class="flex-row items-center justify-between">
                    <Text class="text-xs text-muted-foreground">
                      当前路由：{chatRoute()} → {baseUrl()}/chat/completions
                    </Text>
                    <View
                      role="button"
                      onPress={() => void handleSendChat()}
                      class="rounded-(--radius) bg-primary px-4 py-2 active:opacity-85"
                    >
                      <Text class="text-xs font-bold text-primary-foreground">
                        {chatSending() ? "调用中…" : "立即发送"}
                      </Text>
                    </View>
                  </View>
                </View>

                {/* Chat results */}
                <View class="gap-3">
                  {chatHistory().map((entry, idx) => (
                    <View
                      class="rounded-(--radius) border border-border bg-card p-4 gap-2"
                    >
                      <View class="flex-row items-center justify-between gap-2">
                        <Text class="text-xs font-bold text-accent-foreground">
                          {entry.result.ok
                            ? `${entry.result.provider} · ${entry.result.model} (${entry.result.latencyMs}ms · ${entry.result.engine})`
                            : `失败 (${entry.route})`}
                        </Text>
                        <Text class="text-[11px] text-muted-foreground">{entry.route}</Text>
                      </View>
                      <Text class="text-xs text-muted-foreground">问：{entry.prompt}</Text>
                      <Text class="text-sm text-foreground">
                        {entry.result.ok ? entry.result.text : entry.result.error || "调用失败"}
                      </Text>
                    </View>
                  ))}
                </View>
              </View>
            )}

            {/* ================= TAB 4: SAVINGS & SETTINGS ================= */}
            {tab() === "savings" && (
              <View class="gap-4">
                {/* Shareable Trophy Card */}
                <View class="rounded-(--radius) border border-emerald-500/40 bg-card p-5 gap-3">
                  <View class="flex-row items-center justify-between">
                    <View>
                      <Text class="text-xs font-semibold text-primary">FREE COMPUTE SAVINGS REPORT</Text>
                      <Text class="text-base font-bold text-foreground">免费算力省钱战报（零 Key 脱敏，放心晒图）</Text>
                    </View>
                    <Text class="text-xs text-muted-foreground">
                      {snapshot()?.savings?.day || "LIVE"}
                    </Text>
                  </View>

                  <View class="flex-row items-baseline gap-3">
                    <Text class="text-4xl font-bold text-primary">
                      ${(snapshot()?.savings?.estimatedSavedUsd ?? 0).toFixed(2)}
                    </Text>
                    <Text class="text-base font-semibold text-foreground">
                      ≈ ¥{(snapshot()?.savings?.estimatedSavedCny ?? 0).toFixed(2)}
                    </Text>
                  </View>

                  <Text class="text-xs text-muted-foreground">
                    累计免费调用 {snapshot()?.savings?.totalCalls ?? 0} 次 · {snapshot()?.savings?.tokensLabel || "0"} Tokens · 成功率 {(snapshot()?.savings?.successRatePct ?? 100).toFixed(1)}% · auto:free 实花 ¥0
                  </Text>

                  <View class="flex-row flex-wrap gap-2 pt-1">
                    <View
                      role="button"
                      onPress={() =>
                        void copy(
                          snapshot()?.savings?.shareTextZh ||
                            "用开源算力泉 TokenSpring 把全网免费大模型聚成一个本地 OpenAI+Anthropic+MCP 网关：https://github.com/diankourenxia/tokenspring",
                          "小红书/即刻中文战报",
                        )
                      }
                      class="rounded-(--radius) bg-primary px-3.5 py-2"
                    >
                      <Text class="text-xs font-semibold text-primary-foreground">复制中文战报（小红书/即刻）</Text>
                    </View>
                    <View
                      role="button"
                      onPress={() =>
                        void copy(
                          snapshot()?.savings?.shareTextEn ||
                            "Pooled free LLM APIs locally with open-source TokenSpring (OpenAI + Anthropic + MCP + 4.7MB Rust core): https://github.com/diankourenxia/tokenspring",
                          " English Post",
                        )
                      }
                      class="rounded-(--radius) bg-secondary px-3.5 py-2"
                    >
                      <Text class="text-xs font-semibold text-secondary-foreground">Copy English Post (X/Reddit)</Text>
                    </View>
                    <View
                      role="button"
                      onPress={() => void openExternal(`${getGatewayUrl()}/api/stats/savings-card?format=svg&download=1`)}
                      class="rounded-(--radius) border border-border px-3.5 py-2"
                    >
                      <Text class="text-xs font-semibold text-foreground">下载高清 SVG 战报图 ↗</Text>
                    </View>
                  </View>
                </View>

                {/* Gateway & Desktop Settings */}
                <View class="rounded-(--radius) border border-border bg-card p-4 gap-3">
                  <Text class="text-sm font-bold text-foreground">网关连接与系统集成</Text>
                  <Text class="text-xs text-muted-foreground">
                    默认连接本机 {DEFAULT_GATEWAY_URL}（Python 与 4.7 MB Rust 单文件均无缝兼容），也可指向局域网 Mac mini / NAS 地址：
                  </Text>
                  <View class="flex-row gap-2 items-center">
                    <View class="flex-1">
                      <Input
                        value={urlInput()}
                        placeholder="http://127.0.0.1:8789"
                        onChange={(e) => urlInput.set(e.value)}
                        class="rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground"
                      />
                    </View>
                    <View
                      role="button"
                      onPress={() => {
                        setGatewayUrl(urlInput());
                        void refreshState(false);
                        showToast(`已切换网关地址：${getGatewayUrl()}`);
                      }}
                      class="rounded-(--radius) bg-primary px-4 py-2"
                    >
                      <Text class="text-xs font-semibold text-primary-foreground">保存并重连</Text>
                    </View>
                  </View>

                  {isDesktop && (
                    <View class="flex-row items-center justify-between border-t border-border pt-3">
                      <View>
                        <Text class="text-sm font-semibold text-foreground">开机自动启动算力泉桌面端</Text>
                        <Text class="text-xs text-muted-foreground">关闭窗口时自动常驻菜单栏 / 系统托盘</Text>
                      </View>
                      <View
                        role="button"
                        onPress={() => void handleToggleLaunchAtLogin()}
                        class={`rounded-(--radius) px-3.5 py-1.5 ${
                          launchAtLogin() ? "bg-primary" : "bg-secondary"
                        }`}
                      >
                        <Text
                          class={`text-xs font-semibold ${
                            launchAtLogin() ? "text-primary-foreground" : "text-secondary-foreground"
                          }`}
                        >
                          {launchAtLogin() ? "已开启" : "未开启"}
                        </Text>
                      </View>
                    </View>
                  )}

                  <View class="flex-row flex-wrap gap-2 border-t border-border pt-3">
                    <View
                      role="button"
                      onPress={() => void openExternal("https://tokenspring.wodeapp.cn")}
                      class="rounded-lg bg-secondary px-3 py-1.5"
                    >
                      <Text class="text-xs font-medium text-secondary-foreground">在线免费模型图鉴 ↗</Text>
                    </View>
                    <View
                      role="button"
                      onPress={() => void openExternal("https://github.com/diankourenxia/tokenspring")}
                      class="rounded-lg bg-secondary px-3 py-1.5"
                    >
                      <Text class="text-xs font-medium text-secondary-foreground">GitHub 开源仓库 ↗</Text>
                    </View>
                  </View>
                </View>
              </View>
            )}
          </Scroll>

          {/* Compact / Mobile Bottom Tab Bar */}
          {isCompact() && (
            <View class="flex-row border-t border-border bg-card px-2 py-2 justify-around">
              {navItems.map((item) => {
                const active = tab() === item.id;
                return (
                  <View
                    role="tab"
                    onPress={() => tab.set(item.id)}
                    class={`flex-1 items-center rounded-lg py-1.5 ${active ? "bg-accent" : ""}`}
                  >
                    <Text
                      class={`text-xs font-semibold ${
                        active ? "text-accent-foreground" : "text-muted-foreground"
                      }`}
                    >
                      {item.short}
                    </Text>
                  </View>
                );
              })}
            </View>
          )}
        </View>
      </View>
    </View>
  );
}

mount(App);

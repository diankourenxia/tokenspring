import AppKit
import Combine
import SwiftUI
import WebKit

private let kGatewayBase = ProcessInfo.processInfo.environment["TOKENSPRING_URL"] ?? "http://127.0.0.1:8789"
private let kExtensionDir: String = {
    if let env = ProcessInfo.processInfo.environment["TOKENSPRING_EXTENSION_DIR"], !env.isEmpty {
        return env
    }
    if let plistVal = Bundle.main.object(forInfoDictionaryKey: "TokenSpringExtensionDir") as? String, !plistVal.isEmpty {
        return plistVal
    }
    return (NSHomeDirectory() as NSString).appendingPathComponent("tokenspring/chrome-extension")
}()

// MARK: - Data Models

struct BalanceInfo: Decodable {
    let checked: Bool?
    let isFreeAvailable: Bool?
    let headline: String?
    let detail: String?
}

struct AccountItem: Decodable, Identifiable {
    let id: String
    let providerId: String
    let providerName: String
    let alias: String?
    let defaultModel: String?
    let enabled: Bool?
    let effectiveStatus: String?
    let remainingToday: Int?
    let dailyLimit: Int?
    let remainingPct: Double?
    let lastLatencyMs: Int?
    let balanceInfo: BalanceInfo?

    var isLive: Bool {
        guard enabled == true else { return false }
        if balanceInfo?.checked == true {
            return balanceInfo?.isFreeAvailable == true
        }
        return effectiveStatus == "healthy" || effectiveStatus == "untested"
    }

    var headlineText: String {
        if let h = balanceInfo?.headline, !h.isEmpty { return h }
        return "今日约剩 \(remainingToday ?? 0) / \(dailyLimit ?? 0) 次"
    }
}

struct AgentManifest: Decodable {
    let copyPromptForAi: String?
}

struct BudgetStatus: Decodable {
    let paidFallbackEnabled: Bool?
    let spentCnyToday: Double?
    let dailyBudgetCny: Double?
}

struct BillingProviderItem: Decodable, Identifiable {
    let providerId: String
    let name: String
    let rechargeUrl: String?
    let cnPay: Bool?
    let minTopup: String?
    var id: String { providerId }
}

struct BillingOverview: Decodable {
    let budget: BudgetStatus?
    let providers: [BillingProviderItem]?
}

struct SnifferLatestEvent: Decodable {
    let title: String?
    let score: Int?
    let sourceName: String?
}

struct SnifferSummary: Decodable {
    let enabled: Bool?
    let okSources: Int?
    let totalSources: Int?
    let unreadCount: Int?
    let totalEvents: Int?
    let latestEvent: SnifferLatestEvent?
}

struct BootstrapPayload: Decodable {
    let accounts: [AccountItem]?
    let agentManifest: AgentManifest?
    let billing: BillingOverview?
    let sniffer: SnifferSummary?
}

struct RefreshAllResponse: Decodable {
    let accounts: [AccountItem]?
    let agentManifest: AgentManifest?
    let billing: BillingOverview?
    let available: Int?
    let checked: Int?
}

// MARK: - Live Store

final class TokenSpringStore: ObservableObject {
    @Published var online: Bool = false
    @Published var liveAccounts: [AccountItem] = []
    @Published var totalRemaining: Int = 0
    @Published var copyPromptForAi: String = "\(kGatewayBase)/llms.txt"
    @Published var refreshingBalances: Bool = false
    @Published var toastText: String = ""
    @Published var pinnedFloating: Bool = true
    @Published var paidFallbackEnabled: Bool = false
    @Published var dailyBudgetCny: Double = 5.0
    @Published var spentCnyToday: Double = 0.0
    @Published var cnRechargeProviders: [BillingProviderItem] = []
    @Published var snifferOnlineSources: Int = 0
    @Published var snifferTotalSources: Int = 13
    @Published var snifferUnreadCount: Int = 0
    @Published var snifferLatestTitle: String = ""

    private var timer: Timer?
    private var toastTask: DispatchWorkItem?
    var onStatusChange: ((Bool, Int, Int) -> Void)?

    init() {
        fetchBootstrap()
        timer = Timer.scheduledTimer(withTimeInterval: 28, repeats: true) { [weak self] _ in
            self?.fetchBootstrap()
        }
    }

    deinit {
        timer?.invalidate()
    }

    func showToast(_ msg: String) {
        DispatchQueue.main.async {
            self.toastText = msg
            self.toastTask?.cancel()
            let item = DispatchWorkItem { [weak self] in self?.toastText = "" }
            self.toastTask = item
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.4, execute: item)
        }
    }

    private func makeDirectSession() -> URLSession {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]
        cfg.timeoutIntervalForRequest = 12
        cfg.timeoutIntervalForResource = 35
        return URLSession(configuration: cfg)
    }

    func fetchBootstrap() {
        guard let url = URL(string: "\(kGatewayBase)/api/bootstrap") else { return }
        var req = URLRequest(url: url)
        req.cachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        makeDirectSession().dataTask(with: req) { [weak self] data, _, err in
            guard let self else { return }
            guard err == nil, let data, let payload = try? JSONDecoder().decode(BootstrapPayload.self, from: data) else {
                DispatchQueue.main.async {
                    self.online = false
                    self.onStatusChange?(false, 0, 0)
                }
                return
            }
            let live = (payload.accounts ?? []).filter { $0.isLive }
            let cap = live.reduce(0) { $0 + max(0, $1.remainingToday ?? 0) }
            DispatchQueue.main.async {
                self.online = true
                self.liveAccounts = live
                self.totalRemaining = cap
                if let p = payload.agentManifest?.copyPromptForAi, !p.isEmpty {
                    self.copyPromptForAi = p
                }
                if let b = payload.billing {
                    self.paidFallbackEnabled = b.budget?.paidFallbackEnabled == true
                    self.dailyBudgetCny = b.budget?.dailyBudgetCny ?? 5.0
                    self.spentCnyToday = b.budget?.spentCnyToday ?? 0.0
                    self.cnRechargeProviders = (b.providers ?? []).filter { $0.cnPay == true && !($0.rechargeUrl ?? "").isEmpty }.prefix(5).map { $0 }
                }
                if let sn = payload.sniffer {
                    self.snifferOnlineSources = sn.okSources ?? 0
                    self.snifferTotalSources = sn.totalSources ?? 13
                    self.snifferUnreadCount = sn.unreadCount ?? 0
                    self.snifferLatestTitle = sn.latestEvent?.title ?? ""
                }
                self.onStatusChange?(true, live.count, cap)
            }
        }.resume()
    }

    func refreshAllBalances() {
        guard !refreshingBalances, let url = URL(string: "\(kGatewayBase)/api/balance/refresh-all") else { return }
        DispatchQueue.main.async {
            self.refreshingBalances = true
            self.showToast("正在核验各免费通道真实余额…")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        makeDirectSession().dataTask(with: req) { [weak self] data, _, err in
            guard let self else { return }
            DispatchQueue.main.async { self.refreshingBalances = false }
            guard err == nil, let data, let res = try? JSONDecoder().decode(RefreshAllResponse.self, from: data) else {
                self.showToast("刷新失败，请确认本地网关运行中")
                return
            }
            let live = (res.accounts ?? []).filter { $0.isLive }
            let cap = live.reduce(0) { $0 + max(0, $1.remainingToday ?? 0) }
            DispatchQueue.main.async {
                self.online = true
                self.liveAccounts = live
                self.totalRemaining = cap
                if let p = res.agentManifest?.copyPromptForAi, !p.isEmpty {
                    self.copyPromptForAi = p
                }
                if let b = res.billing {
                    self.paidFallbackEnabled = b.budget?.paidFallbackEnabled == true
                    self.dailyBudgetCny = b.budget?.dailyBudgetCny ?? 5.0
                    self.spentCnyToday = b.budget?.spentCnyToday ?? 0.0
                }
                self.onStatusChange?(true, live.count, cap)
                self.showToast("已刷新：\(res.available ?? live.count)/\(res.checked ?? live.count) 家可用")
            }
        }.resume()
    }

    func copyToClipboard(_ text: String, label: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        showToast("已复制\(label)")
    }

    func revealExtensionFolder() {
        let url = URL(fileURLWithPath: kExtensionDir)
        NSWorkspace.shared.activateFileViewerSelecting([url])
        copyToClipboard(kExtensionDir, label: "侧边栏插件路径")
    }

    func openUrlString(_ raw: String) {
        if let url = URL(string: raw) {
            NSWorkspace.shared.open(url)
        }
    }

    func openInDefaultBrowser() {
        if let url = URL(string: "\(kGatewayBase)/") {
            NSWorkspace.shared.open(url)
        }
    }
}

// MARK: - Embedded Floating WKWebView Workbench

struct TokenSpringWebView: NSViewRepresentable {
    let reloadToken: Int

    func makeNSView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        let wv = WKWebView(frame: .zero, configuration: cfg)
        wv.setValue(false, forKey: "drawsBackground")
        wv.allowsBackForwardNavigationGestures = true
        if let url = URL(string: "\(kGatewayBase)/") {
            wv.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
        }
        return wv
    }

    func updateNSView(_ wv: WKWebView, context: Context) {
        if context.coordinator.lastReloadToken != reloadToken {
            context.coordinator.lastReloadToken = reloadToken
            if let url = URL(string: "\(kGatewayBase)/") {
                wv.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
            }
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    final class Coordinator {
        var lastReloadToken: Int = 0
    }
}

struct FloatingWorkbenchView: View {
    @ObservedObject var store: TokenSpringStore
    let onTogglePin: (Bool) -> Void
    @State private var reloadToken: Int = 0

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "drop.fill")
                    .foregroundColor(Color(red: 0.05, green: 0.43, blue: 0.31))
                Text("算力泉 · 独立悬浮工作台")
                    .font(.system(size: 13, weight: .bold))
                Text(store.online ? "\(store.liveAccounts.count) 家已通" : "离线")
                    .font(.system(size: 11, weight: .semibold))
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(store.online ? Color.green.opacity(0.14) : Color.orange.opacity(0.16))
                    .foregroundColor(store.online ? Color(red: 0.05, green: 0.48, blue: 0.33) : .orange)
                    .clipShape(Capsule())

                Spacer()

                Button {
                    store.pinnedFloating.toggle()
                    onTogglePin(store.pinnedFloating)
                } label: {
                    Label(store.pinnedFloating ? "已置顶" : "置顶", systemImage: store.pinnedFloating ? "pin.fill" : "pin")
                        .font(.system(size: 11.5, weight: .semibold))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button {
                    reloadToken += 1
                    store.fetchBootstrap()
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .help("刷新页面与余额")

                Button {
                    store.copyToClipboard(store.copyPromptForAi, label: "给 AI 的免费调用说明")
                } label: {
                    Text("复制给 AI")
                        .font(.system(size: 11.5, weight: .semibold))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button {
                    store.revealExtensionFolder()
                } label: {
                    Text("侧边栏插件")
                        .font(.system(size: 11.5, weight: .semibold))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .help("在 Finder 打开 Chrome 侧边栏插件目录")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(.ultraThinMaterial)

            Divider()

            TokenSpringWebView(reloadToken: reloadToken)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .overlay(alignment: .bottom) {
            if !store.toastText.isEmpty {
                Text(store.toastText)
                    .font(.system(size: 12, weight: .semibold))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 7)
                    .background(Color.black.opacity(0.84))
                    .foregroundColor(.white)
                    .clipShape(Capsule())
                    .padding(.bottom, 14)
                    .transition(.opacity)
            }
        }
    }
}

// MARK: - Menu Bar Popover UI

struct MenuBarPopoverView: View {
    @ObservedObject var store: TokenSpringStore
    let onOpenWorkbench: () -> Void
    let onQuit: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            // Header
            HStack(spacing: 8) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8)
                        .fill(Color(red: 0.05, green: 0.29, blue: 0.21))
                        .frame(width: 28, height: 28)
                    Image(systemName: "drop.fill")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundColor(Color(red: 0.92, green: 0.99, blue: 0.96))
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text("算力泉 TokenSpring")
                        .font(.system(size: 13.5, weight: .bold))
                    Text(store.online ? "本地免费聚流网关在线 · :8789" : "本地网关离线（127.0.0.1:8789）")
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                }
                Spacer()
                Circle()
                    .fill(store.online ? Color.green : Color.orange)
                    .frame(width: 8, height: 8)
            }

            // Live KPIs
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("已连通通道")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    Text("\(store.liveAccounts.count) 家")
                        .font(.system(size: 18, weight: .heavy, design: .rounded))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
                .background(Color.primary.opacity(0.04))
                .cornerRadius(10)

                VStack(alignment: .leading, spacing: 2) {
                    Text("今日剩余免费调用")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    Text("\(store.totalRemaining.formatted()) 次")
                        .font(.system(size: 18, weight: .heavy, design: .rounded))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
                .background(Color.primary.opacity(0.04))
                .cornerRadius(10)
            }

            // Live Sniffer Strip
            Button(action: onOpenWorkbench) {
                HStack(spacing: 6) {
                    Circle()
                        .fill(store.snifferUnreadCount > 0 ? Color.orange : Color.green)
                        .frame(width: 7, height: 7)
                    VStack(alignment: .leading, spacing: 1) {
                        HStack(spacing: 5) {
                            Text("实时免费 Token 嗅探")
                                .font(.system(size: 11.5, weight: .semibold))
                            Text("\(store.snifferOnlineSources)/\(store.snifferTotalSources) 源")
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary)
                            if store.snifferUnreadCount > 0 {
                                Text("\(store.snifferUnreadCount) 条新线索")
                                    .font(.system(size: 10, weight: .bold))
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(Color.orange.opacity(0.18))
                                    .foregroundColor(.orange)
                                    .clipShape(Capsule())
                            }
                        }
                        if !store.snifferLatestTitle.isEmpty {
                            Text(store.snifferLatestTitle)
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                        }
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(Color.primary.opacity(0.04))
                .cornerRadius(9)
            }
            .buttonStyle(.plain)

            // Primary CTA: Open Independent Floating Window
            Button(action: onOpenWorkbench) {
                HStack {
                    Image(systemName: "macwindow.on.rectangle")
                    Text("打开独立悬浮工作台（常驻不跳走）")
                        .font(.system(size: 12.5, weight: .bold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 5)
            }
            .buttonStyle(.borderedProminent)
            .tint(Color(red: 0.05, green: 0.43, blue: 0.31))

            // Quick Actions Row
            HStack(spacing: 7) {
                Button {
                    store.refreshAllBalances()
                } label: {
                    Label(store.refreshingBalances ? "核验中…" : "刷余额", systemImage: "arrow.clockwise")
                        .font(.system(size: 11.5, weight: .semibold))
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(store.refreshingBalances)

                Button {
                    store.copyToClipboard(store.copyPromptForAi, label: "给 AI 的说明")
                } label: {
                    Label("复制给 AI", systemImage: "doc.on.doc")
                        .font(.system(size: 11.5, weight: .semibold))
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)

                Button {
                    store.copyToClipboard("\(kGatewayBase)/v1", label: "接口地址")
                } label: {
                    Text("/v1")
                        .font(.system(size: 11.5, weight: .bold, design: .monospaced))
                }
                .buttonStyle(.bordered)
            }

            Divider()

            // Live Channels List
            if store.liveAccounts.isEmpty {
                Text(store.online ? "还没有已连通的免费通道，点上方打开工作台或 Chrome 侧边栏一键领 Key。" : "请先启动本地算力泉服务。")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 6)
            } else {
                ScrollView {
                    VStack(spacing: 6) {
                        ForEach(store.liveAccounts) { acc in
                            HStack(alignment: .top, spacing: 8) {
                                Circle()
                                    .fill(Color.green)
                                    .frame(width: 7, height: 7)
                                    .padding(.top, 5)
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack {
                                        Text(acc.providerName)
                                            .font(.system(size: 12, weight: .bold))
                                        Spacer()
                                        if let ms = acc.lastLatencyMs, ms > 0 {
                                            Text("\(ms)ms")
                                                .font(.system(size: 10.5, design: .monospaced))
                                                .foregroundColor(.secondary)
                                        }
                                    }
                                    Text(acc.headlineText)
                                        .font(.system(size: 11))
                                        .foregroundColor(Color(red: 0.05, green: 0.48, blue: 0.33))
                                        .lineLimit(1)
                                }
                            }
                            .padding(.horizontal, 9)
                            .padding(.vertical, 7)
                            .background(Color.primary.opacity(0.035))
                            .cornerRadius(9)
                        }
                    }
                }
                .frame(maxHeight: 155)
            }

            if !store.cnRechargeProviders.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Text("官方充值（微信/支付宝）")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(.secondary)
                        Spacer()
                        Text(store.paidFallbackEnabled
                             ? String(format: "兜底开 · ¥%.2f/%.0f", store.spentCnyToday, store.dailyBudgetCny)
                             : "纯免费保护")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundColor(store.paidFallbackEnabled ? Color(red: 0.05, green: 0.48, blue: 0.33) : .secondary)
                    }
                    HStack(spacing: 5) {
                        ForEach(store.cnRechargeProviders) { prov in
                            Button(prov.name.components(separatedBy: " ").first ?? prov.name) {
                                if let u = prov.rechargeUrl { store.openUrlString(u) }
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                            .font(.system(size: 10.5, weight: .semibold))
                        }
                    }
                }
            }

            Divider()

            // Footer utility links
            HStack {
                Button("Chrome 侧边栏插件") { store.revealExtensionFolder() }
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundColor(Color(red: 0.05, green: 0.43, blue: 0.31))
                Text("·").foregroundColor(.secondary)
                Button("浏览器打开") { store.openInDefaultBrowser() }
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                Spacer()
                Button("退出", action: onQuit)
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
            }
        }
        .padding(14)
        .frame(width: 344)
        .overlay(alignment: .bottom) {
            if !store.toastText.isEmpty {
                Text(store.toastText)
                    .font(.system(size: 11.5, weight: .semibold))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 6)
                    .background(Color.black.opacity(0.84))
                    .foregroundColor(.white)
                    .clipShape(Capsule())
                    .padding(.bottom, 10)
            }
        }
    }
}

// MARK: - AppDelegate (NSStatusItem + NSPopover + Floating Window)

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var popover: NSPopover!
    private var workbenchWindow: NSWindow?
    private let store = TokenSpringStore()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        updateMenuBarTitle(online: false, count: 0, cap: 0)
        if let btn = statusItem.button {
            btn.action = #selector(togglePopover(_:))
            btn.target = self
        }

        store.onStatusChange = { [weak self] online, count, cap in
            self?.updateMenuBarTitle(online: online, count: count, cap: cap)
        }

        popover = NSPopover()
        popover.behavior = .transient
        popover.animates = true
        popover.contentViewController = NSHostingController(
            rootView: MenuBarPopoverView(
                store: store,
                onOpenWorkbench: { [weak self] in self?.openFloatingWorkbench() },
                onQuit: { NSApp.terminate(nil) }
            )
        )
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openFloatingWorkbench()
        return true
    }

    private func formatCompact(_ n: Int) -> String {
        if n >= 10000 { return String(format: "%.1fw", Double(n) / 10000.0) }
        if n >= 1000 { return String(format: "%.1fk", Double(n) / 1000.0) }
        return "\(n)"
    }

    private func updateMenuBarTitle(online: Bool, count: Int, cap: Int) {
        guard let btn = statusItem.button else { return }
        if let img = NSImage(systemSymbolName: "drop.fill", accessibilityDescription: "算力泉") {
            img.isTemplate = true
            btn.image = img
            btn.imagePosition = .imageLeading
        }
        btn.title = online ? " \(count)家·\(formatCompact(cap))" : " 离线"
    }

    @objc private func togglePopover(_ sender: Any?) {
        guard let btn = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            store.fetchBootstrap()
            popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    func openFloatingWorkbench() {
        popover.performClose(nil)
        if let win = workbenchWindow {
            win.level = store.pinnedFloating ? .floating : .normal
            win.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }

        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let w: CGFloat = min(980, screen.width * 0.66)
        let h: CGFloat = min(740, screen.height * 0.84)
        let x = screen.maxX - w - 24
        let y = screen.maxY - h - 24

        let win = NSWindow(
            contentRect: NSRect(x: x, y: y, width: w, height: h),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        win.title = "算力泉 TokenSpring"
        win.isReleasedWhenClosed = false
        win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        win.level = store.pinnedFloating ? .floating : .normal
        win.contentViewController = NSHostingController(
            rootView: FloatingWorkbenchView(store: store) { [weak win] pinned in
                win?.level = pinned ? .floating : .normal
            }
        )
        workbenchWindow = win
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}

@main
struct TokenSpringMain {
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.run()
    }
}

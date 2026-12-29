const CATALOG_URL = "__CATALOG_JSON_URL__";
const GIT_REPO_URL = "https://github.com/diankourenxia/tokenspring";

const CAP_LABELS = {
  coding: "代码",
  reasoning: "推理",
  fast: "极速",
  vision: "视觉",
  giant: "超大杯",
  longctx: "长文",
};

const SCENARIOS = [
  { id: "strong", name: "全能最强旗舰", desc: "只看 S 级顶尖模型" },
  { id: "coding", name: "写代码 / Agent", desc: "编程与工具调用强" },
  { id: "reasoning", name: "深度推理思考", desc: "数学逻辑与复杂分析" },
  { id: "cn", name: "国内直连秒回", desc: "免代理低延迟直连" },
  { id: "giant", name: "超大参数重器", desc: "120B–550B 顶级体量" },
  { id: "vision", name: "视觉与长文本", desc: "多模态看图与 1M 长文" },
];

const DEPLOY_SNIPPET = `# 1. 克隆开源仓库（零第三方依赖，仅需 Python 3.10+）
git clone https://github.com/diankourenxia/tokenspring.git
cd tokenspring

# 2. 启动本地聚流网关 + Web 图鉴控制台 + HTTP MCP
python3 serve.py --host 127.0.0.1 --port 8789

# 3. 可选：macOS 后台常驻 + 全局 CLI（tokenspring）
bash scripts/install_launchagent.sh
bash scripts/install_cli.sh`;

const MCP_STDIO_SNIPPET = `{
  "mcpServers": {
    "tokenspring": {
      "command": "python3",
      "args": ["/path/to/tokenspring/mcp_server.py"],
      "env": {
        "TOKENSPRING_API_URL": "http://127.0.0.1:8789"
      }
    }
  }
}`;

const MCP_HTTP_SNIPPET = `# 列出全部 6 个 MCP 工具
curl -s http://127.0.0.1:8789/api/mcp/tools

# 通过 HTTP JSON-RPC 2.0 检索国内直连 S 级免费模型
curl -s http://127.0.0.1:8789/mcp \\
  -H "Content-Type: application/json" \\
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "tokenspring_list_models",
      "arguments": { "region": "cn", "minTier": "S" }
    }
  }'`;

const state = {
  catalog: null,
  view: "family",
  scenario: "",
  search: "",
  region: "all",
  tier: "SA",
  mcpTab: "stdio",
};

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));

let noticeTimer = null;
function showNotice(msg) {
  const el = $("tsNotice");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    showNotice(`已复制 ${label}`);
  } catch {
    showNotice("复制失败，请手动选中");
  }
}

function matchesScenario(m, pl, sc) {
  if (!sc) return true;
  const tags = m.tags || [];
  if (sc === "strong") return m.tier === "S";
  if (sc === "coding") return tags.includes("coding");
  if (sc === "reasoning") return tags.includes("reasoning");
  if (sc === "cn") return Boolean(pl ? pl.cnDirect : m.cnDirect);
  if (sc === "giant") return tags.includes("giant");
  if (sc === "vision") return tags.includes("vision") || tags.includes("longctx");
  return true;
}

function renderCaps(tags, limit = 3) {
  return (tags || []).slice(0, limit).map((t) => {
    const lbl = CAP_LABELS[t];
    return lbl ? `<span class="ts-cap ts-cap-${esc(t)}">${lbl}</span>` : "";
  }).join("");
}

function buildMarkdownFromCatalog(cat) {
  const lines = [
    "# 算力泉 TokenSpring · 免费平台与模型全景清单",
    `- GitHub: ${GIT_REPO_URL}`,
    `- MCP HTTP: POST http://127.0.0.1:8789/mcp | Stdio: python3 mcp_server.py`,
    "",
    "| 平台 | 线路 | 限速 | 可用免费模型（S / A 级） |",
    "|------|------|------|--------------------------|",
  ];
  for (const pl of cat.platforms || []) {
    const reg = pl.cnDirect ? "国内直连" : (pl.isKeyless ? "免Key" : pl.regionLabel);
    const ms = (pl.activeModels || []).map((m) => `\`[${m.tier}] ${m.id}\``).join("、") || "仅 B 级兜底";
    lines.push(`| **${pl.name}** | ${reg} | ${pl.rpmLimit || 0} RPM | ${ms} |`);
  }
  return lines.join("\n") + "\n";
}

function renderCatalog() {
  const cat = state.catalog;
  if (!cat) return;
  const sum = cat.summary || {};

  $("tsSnapshotTime").textContent = (cat.generatedAt || "").replace("T", " ").slice(0, 19);

  $("tsKpiGrid").innerHTML = `
    <div class="ts-kpi k-emerald">
      <div class="ts-kpi-lbl">已实测真免费平台</div>
      <div class="ts-kpi-val">${sum.platformCount || 0} 家</div>
      <div class="ts-kpi-sub">国内直连 ${sum.cnPlatformCount || 0} 家 · 海外与聚合 ${sum.globalPlatformCount || 0} 家</div>
    </div>
    <div class="ts-kpi k-gold">
      <div class="ts-kpi-lbl">S / A 级可用免费模型</div>
      <div class="ts-kpi-val">${sum.activeModelCount || 0} 个</div>
      <div class="ts-kpi-sub">S 级旗舰 ${sum.sTierModelCount || 0} 个 · A 级主力 ${sum.aTierModelCount || 0} 个</div>
    </div>
    <div class="ts-kpi k-sky">
      <div class="ts-kpi-lbl">模型家族与免 Key 通道</div>
      <div class="ts-kpi-val">${(cat.families || []).length} 系 / ${sum.keylessPlatformCount || 0} 路</div>
      <div class="ts-kpi-sub">支持 OpenAI / Anthropic / MCP 三协议接入</div>
    </div>
    <div class="ts-kpi k-rose">
      <div class="ts-kpi-lbl">已自动过滤避坑</div>
      <div class="ts-kpi-val">${(sum.filteredModelCount || 0) + (sum.retiredPlatformCount || 0)} 项</div>
      <div class="ts-kpi-sub">${sum.filteredModelCount || 0} 弱模型 · ${sum.retiredPlatformCount || 0} 付费/限次平台</div>
    </div>
  `;

  const allFlat = [];
  for (const pl of cat.platforms || []) {
    for (const m of pl.activeModels || []) allFlat.push({ m, pl });
  }
  $("tsScenarioGrid").innerHTML = SCENARIOS.map((sc) => {
    const cnt = allFlat.filter(({ m, pl }) => matchesScenario(m, pl, sc.id)).length;
    const active = state.scenario === sc.id ? "active" : "";
    return `
      <button class="ts-sc ${active}" type="button" data-sc="${sc.id}">
        <div class="ts-sc-top"><span class="ts-sc-dot"></span><span class="ts-sc-cnt">${cnt} 个</span></div>
        <div class="ts-sc-name">${sc.name}</div>
        <div class="ts-sc-desc">${sc.desc}</div>
      </button>`;
  }).join("");

  const q = state.search.trim().toLowerCase();
  const region = state.region;
  const tierMode = state.tier;
  const sc = state.scenario;
  const root = $("tsCatalogRoot");

  function filterPlat(pl) {
    if (region === "cn" && !pl.cnDirect) return null;
    if (region === "global" && pl.cnDirect) return null;
    if (region === "keyless" && !pl.isKeyless) return null;

    let models = tierMode === "S"
      ? (pl.activeModels || []).filter((m) => m.tier === "S")
      : (tierMode === "ALL"
        ? [...(pl.activeModels || []), ...(pl.filteredModels || []).filter((m) => m.tier === "B")]
        : (pl.activeModels || []).slice());
    if (sc) models = models.filter((m) => matchesScenario(m, pl, sc));

    const platHit = !q || pl.name.toLowerCase().includes(q) || pl.providerId.toLowerCase().includes(q) || (pl.quotaNote || "").toLowerCase().includes(q);
    const matched = q ? models.filter((m) =>
      m.id.toLowerCase().includes(q) ||
      (m.humanName || "").toLowerCase().includes(q) ||
      (m.familyLabel || "").toLowerCase().includes(q)
    ) : models;
    if (q && !platHit && matched.length === 0) return null;
    const display = (q && !platHit) ? matched : models;
    if ((sc || tierMode === "S") && display.length === 0) return null;
    return { pl, display };
  }

  if (state.view === "family") {
    const cards = (cat.families || []).map((fam) => {
      const items = (fam.models || []).filter((m) => {
        if (region === "cn" && !m.cnDirect) return false;
        if (region === "global" && m.cnDirect) return false;
        if (region === "keyless" && !m.isKeyless) return false;
        if (tierMode === "S" && m.tier !== "S") return false;
        if (sc && !matchesScenario(m, null, sc)) return false;
        if (q) {
          const hay = `${fam.familyLabel} ${fam.familyDesc} ${m.id} ${m.humanName} ${m.providerName} ${m.providerId}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      if (!items.length) return null;
      const platCnt = new Set(items.map((x) => x.providerId)).size;
      const sCnt = items.filter((x) => x.tier === "S").length;
      return { fam, items, platCnt, sCnt };
    }).filter(Boolean);

    root.innerHTML = cards.length
      ? `<div class="ts-grid-2">${cards.map(({ fam, items, platCnt, sCnt }) => `
          <article class="ts-fam-card fam-${esc(fam.family)}">
            <div class="ts-fam-head">
              <div>
                <div class="ts-fam-title">${esc(fam.familyLabel)}</div>
                <div class="ts-fam-desc">${esc(fam.familyDesc)}</div>
              </div>
              <div class="ts-fam-counts">
                <span class="ts-tag ts-tag-sky">跨 ${platCnt} 平台</span>
                ${sCnt ? `<span class="ts-tier ts-tier-S">${sCnt} S级</span>` : ""}
              </div>
            </div>
            <div class="ts-fam-body">
              ${items.map((m) => {
                const pCls = m.cnDirect ? "ts-tag-cn" : (m.isKeyless ? "ts-tag-keyless" : "ts-tag-sky");
                return `
                  <div class="ts-mitem">
                    <div class="ts-mitem-r1">
                      <div class="ts-mitem-left">
                        <span class="ts-tier ts-tier-${esc(m.tier)}">${esc(m.tier)}</span>
                        <span class="ts-mname" title="${esc(m.id)}">${esc(m.humanName || m.id)}</span>
                      </div>
                      <button class="ts-act" type="button" data-copy="${esc(m.callModel)}">复制调用名</button>
                    </div>
                    <div class="ts-mitem-r2">
                      <span class="ts-tag ${pCls}">${esc(m.providerName)}</span>
                      ${renderCaps(m.tags, 3)}
                      <span style="margin-left:auto;font-size:12px;color:var(--ink-3);">${m.rpmLimit || 0} RPM</span>
                    </div>
                  </div>`;
              }).join("")}
            </div>
          </article>`).join("")}</div>`
      : `<div class="ts-card">没有匹配的免费模型，点一下当前选中的场景卡即可取消筛选。</div>`;
  } else if (state.view === "platform") {
    const rows = (cat.platforms || []).map(filterPlat).filter(Boolean);
    root.innerHTML = rows.length
      ? `<div class="ts-grid-2">${rows.map(({ pl, display }) => {
          const cls = pl.cnDirect ? "is-cn" : (pl.isKeyless ? "is-keyless" : "");
          const rTag = pl.cnDirect
            ? `<span class="ts-tag ts-tag-cn">国内直连</span>`
            : (pl.isKeyless ? `<span class="ts-tag ts-tag-keyless">免 Key 免费</span>` : `<span class="ts-tag ts-tag-sky">${esc(pl.regionLabel)}</span>`);
          const portal = pl.portalUrl
            ? `<a class="ts-act" href="${esc(pl.portalUrl)}" target="_blank" rel="noopener">官网入口</a>`
            : "";
          const chips = display.length
            ? display.map((m) => `
                <button class="ts-chip fam-${esc(m.family || "other")}" type="button" data-copy="${esc(m.callModel)}" title="点击复制：${esc(m.callModel)}">
                  <span class="ts-chip-dot"></span>
                  <span class="ts-tier ts-tier-${esc(m.tier)}">${esc(m.tier)}</span>
                  <span>${esc(m.humanName || m.id)}</span>
                </button>`).join("")
            : `<span style="font-size:12px;color:var(--ink-3);">当前门槛下仅作 B 级兜底（${(pl.filteredModels || []).length} 个模型）</span>`;
          return `
            <article class="ts-pcard ${cls}">
              <div class="ts-phead">
                <div class="ts-ptitle"><strong>${esc(pl.name)}</strong>${rTag}<span class="ts-tag ts-tag-sky">${pl.rpmLimit || 0} RPM</span></div>
                ${portal}
              </div>
              ${pl.quotaNote ? `<div class="ts-pnote">${esc(pl.quotaNote)}</div>` : ""}
              <div class="ts-chips">${chips}</div>
            </article>`;
        }).join("")}</div>`
      : `<div class="ts-card">没有匹配的免费平台。</div>`;
  } else {
    const rows = (cat.platforms || []).map(filterPlat).filter(Boolean);
    root.innerHTML = rows.length
      ? `<div class="ts-table-wrap"><table class="ts-table">
          <thead><tr><th>平台</th><th>线路</th><th>限速</th><th>可用免费模型（点击复制 provider::model）</th></tr></thead>
          <tbody>
            ${rows.map(({ pl, display }) => {
              const rTag = pl.cnDirect
                ? `<span class="ts-tag ts-tag-cn">国内直连</span>`
                : (pl.isKeyless ? `<span class="ts-tag ts-tag-keyless">免 Key</span>` : `<span class="ts-tag ts-tag-sky">${esc(pl.regionLabel)}</span>`);
              const chips = display.length
                ? `<div class="ts-chips">${display.map((m) => `
                    <button class="ts-chip fam-${esc(m.family || "other")}" type="button" data-copy="${esc(m.callModel)}">
                      <span class="ts-chip-dot"></span>
                      <span class="ts-tier ts-tier-${esc(m.tier)}">${esc(m.tier)}</span>
                      <span>${esc(m.humanName || m.id)}</span>
                    </button>`).join("")}</div>`
                : `<span style="color:var(--ink-3);">仅 B 级兜底</span>`;
              return `<tr><td><strong>${esc(pl.name)}</strong><div style="font-size:12px;color:var(--ink-3);">${esc(pl.providerId)}</div></td><td>${rTag}</td><td style="white-space:nowrap;">${pl.rpmLimit || 0} RPM</td><td>${chips}</td></tr>`;
            }).join("")}
          </tbody>
        </table></div>`
      : `<div class="ts-card">没有匹配的免费平台。</div>`;
  }

  // Retired & Unclaimed cards
  const ret = cat.retiredProviders || [];
  $("tsRetiredCount").textContent = `${ret.length} 家`;
  $("tsRetiredList").innerHTML = ret.map((r) => `
    <div class="ts-extra-row">
      <div><strong>${esc(r.name)}</strong> <code>${esc(r.providerId)}</code></div>
      <div class="ts-extra-sub">${esc(r.reason)}</div>
    </div>`).join("");

  const uncl = cat.unclaimedPresets || [];
  $("tsUnclaimedCount").textContent = `${uncl.length} 家`;
  $("tsUnclaimedList").innerHTML = uncl.slice(0, 10).map((u) => `
    <div class="ts-extra-row">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <span><strong>${esc(u.name)}</strong> <span class="ts-tag ${u.cnDirect ? "ts-tag-cn" : "ts-tag-sky"}">${esc(u.regionLabel)}</span></span>
        ${u.portalUrl ? `<a href="${esc(u.portalUrl)}" target="_blank" rel="noopener" style="font-size:12px;">领 Key</a>` : ""}
      </div>
      <div class="ts-extra-sub">${esc(u.quotaNote || (u.models || []).slice(0, 4).join(" / "))}</div>
    </div>`).join("");
}

function renderDeveloperHub() {
  const cat = state.catalog || {};
  $("codeDeploy").textContent = DEPLOY_SNIPPET;
  $("codeMcp").textContent = state.mcpTab === "stdio" ? MCP_STDIO_SNIPPET : MCP_HTTP_SNIPPET;

  const tools = cat.mcpTools || [];
  $("tsMcpToolsList").innerHTML = tools.map((t) => `
    <div class="ts-tool-item">
      <strong>${esc(t.name)}</strong>
      <p>${esc(t.description)}</p>
    </div>`).join("");

  const eps = cat.endpoints || [];
  $("tsEndpointsList").innerHTML = eps.map((ep) => `
    <button class="ts-ep-row" type="button" data-copy="${esc(ep.value)}">
      <span class="ts-ep-lbl">${esc(ep.label)}</span>
      <span class="ts-ep-val">${esc(ep.value)}</span>
    </button>`).join("");
}

function bindEvents() {
  $("btnToggleTheme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", cur);
  });
  $("btnHeroClone").addEventListener("click", () => copyText("git clone https://github.com/diankourenxia/tokenspring.git && cd tokenspring && python3 serve.py", "一键部署命令"));
  $("btnCopyDeploy").addEventListener("click", () => copyText(DEPLOY_SNIPPET, "部署命令"));
  $("btnCopyGitUrl").addEventListener("click", () => copyText(GIT_REPO_URL, "GitHub 仓库地址"));
  $("btnCopyMcp").addEventListener("click", () => copyText($("codeMcp").textContent || "", "MCP 配置"));
  $("btnCopyCatalogMd").addEventListener("click", () => {
    if (state.catalog) copyText(buildMarkdownFromCatalog(state.catalog), "完整免费模型 Markdown 表格");
  });

  document.querySelectorAll("[data-mcptab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mcpTab = btn.dataset.mcptab || "stdio";
      document.querySelectorAll("[data-mcptab]").forEach((b) => b.classList.toggle("active", b === btn));
      $("codeMcp").textContent = state.mcpTab === "stdio" ? MCP_STDIO_SNIPPET : MCP_HTTP_SNIPPET;
    });
  });

  $("tsScenarioGrid").addEventListener("click", (e) => {
    const b = e.target.closest("[data-sc]");
    if (!b) return;
    state.scenario = state.scenario === b.dataset.sc ? "" : b.dataset.sc;
    renderCatalog();
  });
  $("tsViewSwitch").addEventListener("click", (e) => {
    const b = e.target.closest("[data-view]");
    if (!b) return;
    state.view = b.dataset.view;
    $("tsViewSwitch").querySelectorAll(".ts-vbtn").forEach((el) => el.classList.toggle("active", el === b));
    renderCatalog();
  });
  $("tsSearch").addEventListener("input", (e) => {
    state.search = e.target.value || "";
    renderCatalog();
  });
  $("tsRegionPills").addEventListener("click", (e) => {
    const b = e.target.closest("[data-region]");
    if (!b) return;
    state.region = b.dataset.region;
    $("tsRegionPills").querySelectorAll(".ts-pill").forEach((el) => el.classList.toggle("active", el === b));
    renderCatalog();
  });
  $("tsTierPills").addEventListener("click", (e) => {
    const b = e.target.closest("[data-tier]");
    if (!b) return;
    state.tier = b.dataset.tier;
    $("tsTierPills").querySelectorAll(".ts-pill").forEach((el) => el.classList.toggle("active", el === b));
    renderCatalog();
  });

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    copyText(b.dataset.copy, b.dataset.copy);
  });
}

async function init() {
  bindEvents();
  try {
    const resp = await fetch(CATALOG_URL, { cache: "no-store" });
    state.catalog = await resp.json();
    renderCatalog();
    renderDeveloperHub();
  } catch (err) {
    $("tsCatalogRoot").innerHTML = `<div class="ts-card">加载免费模型清单失败：${esc(err.message)}</div>`;
  }
}

init();

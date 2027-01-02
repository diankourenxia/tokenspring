(() => {
const GIT_REPO_URL = "https://github.com/diankourenxia/tokenspring";

const CAP_LABELS = {
  coding: "代码",
  reasoning: "推理",
  fast: "极速",
  vision: "视觉",
  giant: "超大杯",
  longctx: "长文",
};

const FAM_META = {
  deepseek: ["DeepSeek 深度求索", "推理、代码与中文写作全能王者"],
  glm: ["智谱 GLM", "中文理解强、工具调用稳、响应丝滑"],
  qwen: ["通义千问 Qwen", "中英双语均衡、编程与逻辑极强"],
  gemini: ["Google Gemini / Gemma", "百万级超长上下文、多模态全能"],
  "gpt-oss": ["OpenAI GPT-OSS", "OpenAI 开源旗舰架构，逻辑清晰"],
  nemotron: ["NVIDIA Nemotron", "英伟达大参数推理与视觉重器"],
  "frontier-cn": ["国产新锐旗舰 (Kimi / MiniMax / MiMo / Step)", "国产新一代高智商旗舰，长文本与创意出色"],
  llama: ["Meta Llama", "经典高速开源主力，英文与代码极快"],
  doubao: ["字节豆包 / Coze", "国内极速响应，口语化中文与日常任务很顺"],
  hunyuan: ["腾讯混元", "国内直连高并发，中文摘要与改写利器"],
  cohere: ["Cohere Command-A", "企业级 RAG、检索总结与精准指令遵循"],
  other: ["高潜力开源 / 聚合路由", "社区高口碑免费旗舰与智能路由"],
};
const FAM_ORDER = Object.keys(FAM_META);
const TAG_CODES = ["coding", "reasoning", "fast", "vision", "giant", "longctx"];

const SCENARIOS = [
  { id: "", name: "全部用途" },
  { id: "coding", name: "写代码 / Agent" },
  { id: "reasoning", name: "深度推理" },
  { id: "giant", name: "超大参数 120B+" },
  { id: "vision", name: "视觉与长文" },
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
  view: "platform",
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
  noticeTimer = setTimeout(() => el.classList.remove("show"), 2400);
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    showNotice(`已复制 ${label}`);
  } catch {
    showNotice("复制失败，请手动选中");
  }
}

function inflateCompactCatalog(raw) {
  if (raw && Array.isArray(raw.platforms) && raw.platforms[0]?.providerId) return raw;
  const famMap = {};
  const platforms = (raw.p || []).map((pl) => {
    const [providerId, name, flags, regionLabel, portalUrl, rpmLimit, quotaNote, activeRows, filtRows, estRemainingTokensLabel, dailyLimit] = pl;
    const cnDirect = Boolean(flags & 1);
    const isKeyless = Boolean(flags & 2);
    const quotaMode = (flags & 4) ? "tokens" : "calls";
    const decodeModel = (row) => {
      const [id, humanName, tier, fam, tagMask] = row;
      const tags = [];
      for (let i = 0; i < TAG_CODES.length; i += 1) {
        if (tagMask & (1 << i)) tags.push(TAG_CODES[i]);
      }
      const fInfo = FAM_META[fam] || FAM_META.other;
      return {
        id,
        humanName: humanName || id,
        tier,
        family: fam || "other",
        familyLabel: fInfo[0],
        tags,
        callModel: `${providerId}::${id}`,
      };
    };
    const activeModels = (activeRows || []).map(decodeModel);
    const filteredModels = (filtRows || []).map(decodeModel);
    for (const m of activeModels) {
      const fk = m.family;
      if (!famMap[fk]) {
        const fi = FAM_META[fk] || FAM_META.other;
        famMap[fk] = { family: fk, familyLabel: fi[0], familyDesc: fi[1], models: [], pids: new Set(), sCount: 0 };
      }
      famMap[fk].pids.add(providerId);
      if (m.tier === "S") famMap[fk].sCount += 1;
      famMap[fk].models.push({ ...m, providerId, providerName: name, cnDirect, isKeyless, rpmLimit });
    }
    return { providerId, name, cnDirect, isKeyless, quotaMode, regionLabel, portalUrl, rpmLimit, quotaNote, activeModels, filteredModels, estRemainingTokensLabel: estRemainingTokensLabel || "", dailyLimit: Number(dailyLimit || 0) };
  });
  const families = Object.values(famMap)
    .map((f) => ({ family: f.family, familyLabel: f.familyLabel, familyDesc: f.familyDesc, platformCount: f.pids.size, sCount: f.sCount, models: f.models }))
    .sort((a, b) => (FAM_ORDER.indexOf(a.family) === -1 ? 99 : FAM_ORDER.indexOf(a.family)) - (FAM_ORDER.indexOf(b.family) === -1 ? 99 : FAM_ORDER.indexOf(b.family)));

  return {
    generatedAt: raw.t || "",
    summary: raw.s || {},
    platforms,
    families,
    unclaimedPresets: (raw.u || []).map(([name, cnDirect, regionLabel, portalUrl, quotaNote]) => ({ name, cnDirect: Boolean(cnDirect), regionLabel, portalUrl, quotaNote })),
    retiredProviders: (raw.r || []).map(([providerId, name, reason]) => ({ providerId, name, reason })),
    mcpTools: (raw.mt || []).map(([name, description]) => ({ name, description })),
    agentSummary: raw.ag ? { enabledCount: raw.ag[0], agentPoolTokens: raw.ag[1], agentPoolTokensLabel: raw.ag[2] } : { enabledCount: 0, agentPoolTokens: 0, agentPoolTokensLabel: "0 Tok" },
    statsSummary: raw.st ? { allTimeCalls: raw.st[0], allTimeTokensLabel: raw.st[1], allTimeSavedCny: raw.st[2], totalDownloads: raw.st[3], githubReleaseDownloads: raw.st[4], latestReleaseTag: raw.st[5], releaseAssets: raw.st[6] || [] } : null,
    endpoints: (raw.ep || []).map(([label, value]) => ({ label, value })),
  };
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
  return (tags || []).slice(0, limit).map((t) => (CAP_LABELS[t] ? `<span class="ts-cap ts-cap-${esc(t)}">${CAP_LABELS[t]}</span>` : "")).join("");
}

function buildMarkdownFromCatalog(cat) {
  const lines = [
    "# 算力泉 TokenSpring · 免费平台与模型全景清单",
    `- GitHub: ${GIT_REPO_URL}`,
    "- MCP HTTP: POST http://127.0.0.1:8789/mcp | Stdio: python3 mcp_server.py",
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

function renderFamilyCardHtml({ fam, items, platCnt, sCnt }) {
  return `
    <article class="ts-fam-card fam-${esc(fam.family)}">
      <div class="ts-fam-head">
        <div>
          <div class="ts-fam-title"><span class="ts-fam-dot"></span><span>${esc(fam.familyLabel)}</span></div>
          <div class="ts-fam-desc">${esc(fam.familyDesc)}</div>
        </div>
        <div class="ts-fam-counts">跨 ${platCnt} 平台 · ${items.length} 模型${sCnt ? ` (${sCnt} S级)` : ""}</div>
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
    </article>`;
}

function renderPlatformCardHtml({ pl, display }) {
  const cls = pl.cnDirect ? "is-cn" : (pl.isKeyless ? "is-keyless" : "is-global");
  const rTag = pl.cnDirect
    ? `<span class="ts-tag ts-tag-cn">国内直连</span>`
    : (pl.isKeyless ? `<span class="ts-tag ts-tag-keyless">免 Key</span>` : `<span class="ts-tag ts-tag-sky">${esc(pl.regionLabel)}</span>`);
  const portal = pl.portalUrl ? `<a class="ts-act" href="${esc(pl.portalUrl)}" target="_blank" rel="noopener">官网</a>` : "";
  const mkChip = (m) => `<button class="ts-chip ts-chip-${esc(m.tier)}" type="button" data-copy="${esc(m.callModel)}" title="点击复制：${esc(m.callModel)}"><span class="ts-tier ts-tier-${esc(m.tier)}">${esc(m.tier)}</span><span>${esc(m.humanName || m.id)}</span></button>`;
  const sMods = display.filter((m) => m.tier === "S");
  const aMods = display.filter((m) => m.tier === "A");
  const bMods = display.filter((m) => m.tier === "B");
  const lanes = [];
  if (sMods.length) lanes.push(`<div class="ts-lane ts-lane-S"><div class="ts-lane-head"><span>S 级旗舰</span><span>${sMods.length} 款</span></div><div class="ts-chips">${sMods.map(mkChip).join("")}</div></div>`);
  if (aMods.length) lanes.push(`<div class="ts-lane ts-lane-A"><div class="ts-lane-head"><span>A 级主力</span><span>${aMods.length} 款</span></div><div class="ts-chips">${aMods.map(mkChip).join("")}</div></div>`);
  if (bMods.length) lanes.push(`<div class="ts-lane ts-lane-B"><div class="ts-lane-head"><span>B 级轻量兜底</span><span>${bMods.length} 款</span></div><div class="ts-chips">${bMods.map(mkChip).join("")}</div></div>`);
  const body = lanes.length
    ? `<div class="ts-lanes">${lanes.join("")}</div>`
    : `<div class="ts-lane ts-lane-B"><div class="ts-lane-head"><span>仅 B 级兜底</span><span>${(pl.filteredModels || []).length} 款</span></div></div>`;
  const quotaTag = pl.quotaMode === "tokens"
    ? (pl.estRemainingTokensLabel ? `<span class="ts-tag ts-tag-rpm">${esc(pl.estRemainingTokensLabel)}</span>` : "")
    : (pl.dailyLimit ? `<span class="ts-tag ts-tag-rpm">${pl.dailyLimit.toLocaleString("en-US")} 次/日</span>` : "");
  return `<article class="ts-pcard ${cls}"><div class="ts-phead"><div class="ts-ptitle"><strong>${esc(pl.name)}</strong>${rTag}${quotaTag}<span class="ts-tag ts-tag-rpm">${pl.rpmLimit || 0} RPM</span></div>${portal}</div>${body}</article>`;
}

let renderSeq = 0;

function renderCatalog(isInitial = false) {
  const cat = state.catalog;
  if (!cat) return;
  const seq = ++renderSeq;
  const sum = cat.summary || {};

  $("tsSnapshotTime").textContent = (cat.generatedAt || "").replace("T", " ").slice(0, 19);
  const ag = cat.agentSummary || {};
  const st = cat.statsSummary || {};
  const combTok = Number(sum.tokenPoolRemaining || 0) + Number(ag.agentPoolTokens || 0);
  const fmtTok = (n) => (n >= 1e8 ? `${(n / 1e8).toFixed(2).replace(/\.?0+$/, "")}亿` : (n >= 1e5 ? `${Math.round(n / 1e4).toLocaleString("en-US")}万` : `${Math.round(n / 1e3)}K`));
  const tokClean = combTok > 0 ? `${fmtTok(combTok)} Tok` : (sum.tokenPoolRemainingLabel || "0 Tok").replace(/^≈\s*/, "");
  const tokLbl = combTok > 0 ? `≈ ${tokClean}` : (sum.tokenPoolRemainingLabel || "0 Tok");
  const callDailyFmt = Number(sum.callPoolDaily || 0).toLocaleString("en-US");
  if ($("tsTopQuota")) $("tsTopQuota").textContent = `总免费：${tokLbl} + ${callDailyFmt} 次/日`;
  if ($("tsHeroTok")) $("tsHeroTok").textContent = tokClean;
  if ($("tsHeroCall")) $("tsHeroCall").textContent = `${callDailyFmt} 次/日`;

  if (!isInitial || !$("tsKpiGrid").children.length) {
    $("tsKpiGrid").innerHTML = `
      <div class="ts-kpi k-gold"><div class="ts-kpi-lbl">Token + Agent 免费池</div><div class="ts-kpi-val">${esc(tokLbl)}</div><div class="ts-kpi-sub">${sum.tokenPoolCount || 0} 家按量 API + ${ag.enabledCount || 0} 个本机 Agent（${esc(ag.agentPoolTokensLabel || "0 Tok")}）</div></div>
      <div class="ts-kpi k-cobalt"><div class="ts-kpi-lbl">按次免费池（RPD）</div><div class="ts-kpi-val">${callDailyFmt} 次/日</div><div class="ts-kpi-sub">${sum.callPoolCount || 0} 家按次 · 参考 ${esc(sum.callPoolEstRemainingTokensLabel || "—")}</div></div>
      <div class="ts-kpi"><div class="ts-kpi-lbl">S / A 级免费模型</div><div class="ts-kpi-val">${sum.activeModelCount || 0} 个</div><div class="ts-kpi-sub">S 旗舰 ${sum.sTierModelCount || 0} · A 主力 ${sum.aTierModelCount || 0} · ${sum.platformCount || 0} 家平台</div></div>
      <div class="ts-kpi"><div class="ts-kpi-lbl">实测调用 / 发布下载</div><div class="ts-kpi-val">${Number(st.allTimeCalls || 0).toLocaleString("en-US")} 次</div><div class="ts-kpi-sub">累计 ${esc(st.allTimeTokensLabel || "0")} Tok（省 ¥${st.allTimeSavedCny || 0}）· 下载 ${st.totalDownloads || 0} 次</div></div>
    `;
  }

  if (!isInitial || !$("tsScenarioGrid").children.length) {
    const allFlat = [];
    for (const pl of cat.platforms || []) {
      for (const m of pl.activeModels || []) allFlat.push({ m, pl });
    }
    $("tsScenarioGrid").innerHTML = SCENARIOS.map((sc) => {
      const cnt = sc.id ? allFlat.filter(({ m, pl }) => matchesScenario(m, pl, sc.id)).length : allFlat.length;
      const active = state.scenario === sc.id ? "active" : "";
      return `<button class="ts-sc ${active}" type="button" data-sc="${sc.id}"><span class="ts-sc-dot"></span><span>${sc.name}</span><span class="ts-sc-cnt">${cnt}</span></button>`;
    }).join("");
  }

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
      : (tierMode === "A"
        ? (pl.activeModels || []).filter((m) => m.tier === "A")
        : (tierMode === "ALL"
          ? [...(pl.activeModels || []), ...(pl.filteredModels || []).filter((m) => m.tier === "B")]
          : (pl.activeModels || []).slice()));
    if (sc) models = models.filter((m) => matchesScenario(m, pl, sc));

    const platHit = !q || pl.name.toLowerCase().includes(q) || pl.providerId.toLowerCase().includes(q);
    const matched = q ? models.filter((m) => m.id.toLowerCase().includes(q) || (m.humanName || "").toLowerCase().includes(q) || (m.familyLabel || "").toLowerCase().includes(q)) : models;
    if (q && !platHit && matched.length === 0) return null;
    const display = (q && !platHit) ? matched : models;
    if ((sc || tierMode === "S" || tierMode === "A") && display.length === 0) return null;
    return { pl, display };
  }

  if (state.view === "family") {
    const cards = (cat.families || []).map((fam) => {
      const items = (fam.models || []).filter((m) => {
        if (region === "cn" && !m.cnDirect) return false;
        if (region === "global" && m.cnDirect) return false;
        if (region === "keyless" && !m.isKeyless) return false;
        if (tierMode === "S" && m.tier !== "S") return false;
        if (tierMode === "A" && m.tier !== "A") return false;
        if (sc && !matchesScenario(m, null, sc)) return false;
        if (q) {
          const hay = `${fam.familyLabel} ${fam.familyDesc} ${m.id} ${m.humanName} ${m.providerName} ${m.providerId}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      if (!items.length) return null;
      return { fam, items, platCnt: new Set(items.map((x) => x.providerId)).size, sCnt: items.filter((x) => x.tier === "S").length };
    }).filter(Boolean);

    if (!cards.length) {
      root.innerHTML = `<div class="ts-card">没有匹配的免费模型，点击上方「全部可用」即可重置。</div>`;
    } else if (isInitial && cards.length > 4) {
      // Paint top 4 above-the-fold family cards immediately; mount remaining on next animation frame
      root.innerHTML = `<div class="ts-grid-2" id="tsFamGridLive">${cards.slice(0, 4).map(renderFamilyCardHtml).join("")}</div>`;
      requestAnimationFrame(() => {
        if (seq !== renderSeq) return;
        const grid = $("tsFamGridLive");
        if (grid) grid.insertAdjacentHTML("beforeend", cards.slice(4).map(renderFamilyCardHtml).join(""));
      });
    } else {
      root.innerHTML = `<div class="ts-grid-2">${cards.map(renderFamilyCardHtml).join("")}</div>`;
    }
  } else if (state.view === "platform") {
    const rows = (cat.platforms || []).map(filterPlat).filter(Boolean);
    if (!rows.length) {
      root.innerHTML = `<div class="ts-card">没有匹配的免费平台。</div>`;
    } else if (isInitial && rows.length > 6) {
      root.innerHTML = `<div class="ts-grid-2" id="tsPlatGridLive">${rows.slice(0, 6).map(renderPlatformCardHtml).join("")}</div>`;
      requestAnimationFrame(() => {
        if (seq !== renderSeq) return;
        const grid = $("tsPlatGridLive");
        if (grid) grid.insertAdjacentHTML("beforeend", rows.slice(6).map(renderPlatformCardHtml).join(""));
      });
    } else {
      root.innerHTML = `<div class="ts-grid-2">${rows.map(renderPlatformCardHtml).join("")}</div>`;
    }
  } else {
    const rows = (cat.platforms || []).map(filterPlat).filter(Boolean);
    root.innerHTML = rows.length
      ? `<div class="ts-table-wrap"><table class="ts-table"><thead><tr><th>平台</th><th>线路</th><th>限速</th><th>可用免费模型（点击复制 provider::model）</th></tr></thead><tbody>${rows.map(({ pl, display }) => {
          const rTag = pl.cnDirect ? `<span class="ts-tag ts-tag-cn">国内直连</span>` : (pl.isKeyless ? `<span class="ts-tag ts-tag-keyless">免 Key</span>` : `<span class="ts-tag ts-tag-sky">${esc(pl.regionLabel)}</span>`);
          const chips = display.length
            ? `<div class="ts-chips">${display.map((m) => `<button class="ts-chip fam-${esc(m.family || "other")}" type="button" data-copy="${esc(m.callModel)}"><span class="ts-tier ts-tier-${esc(m.tier)}">${esc(m.tier)}</span><span>${esc(m.humanName || m.id)}</span></button>`).join("")}</div>`
            : `<span style="color:var(--ink-3);">仅 B 级兜底</span>`;
          return `<tr><td><strong>${esc(pl.name)}</strong><div style="font-size:12px;color:var(--ink-3);">${esc(pl.providerId)}</div></td><td>${rTag}</td><td style="white-space:nowrap;">${pl.rpmLimit || 0} RPM</td><td>${chips}</td></tr>`;
        }).join("")}</tbody></table></div>`
      : `<div class="ts-card">没有匹配的免费平台。</div>`;
  }
}

function renderBelowFold() {
  const cat = state.catalog || {};
  $("codeDeploy").textContent = DEPLOY_SNIPPET;
  $("codeMcp").textContent = state.mcpTab === "stdio" ? MCP_STDIO_SNIPPET : MCP_HTTP_SNIPPET;

  $("tsMcpToolsList").innerHTML = (cat.mcpTools || []).map((t) => `<div class="ts-tool-item"><strong>${esc(t.name)}</strong><p>${esc(t.description)}</p></div>`).join("");
  $("tsEndpointsList").innerHTML = (cat.endpoints || []).map((ep) => `<button class="ts-ep-row" type="button" data-copy="${esc(ep.value)}"><span class="ts-ep-lbl">${esc(ep.label)}</span><span class="ts-ep-val">${esc(ep.value)}</span></button>`).join("");

  const ret = cat.retiredProviders || [];
  $("tsRetiredCount").textContent = `${ret.length} 家`;
  $("tsRetiredList").innerHTML = ret.map((r) => `<div class="ts-extra-row"><div><strong>${esc(r.name)}</strong> <code>${esc(r.providerId)}</code></div><div class="ts-extra-sub">${esc(r.reason)}</div></div>`).join("");

  const uncl = cat.unclaimedPresets || [];
  $("tsUnclaimedCount").textContent = `${uncl.length} 家`;
  $("tsUnclaimedList").innerHTML = uncl.slice(0, 10).map((u) => `<div class="ts-extra-row"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;"><span><strong>${esc(u.name)}</strong> <span class="ts-tag ${u.cnDirect ? "ts-tag-cn" : "ts-tag-sky"}">${esc(u.regionLabel)}</span></span>${u.portalUrl ? `<a href="${esc(u.portalUrl)}" target="_blank" rel="noopener" style="font-size:12px;">领 Key</a>` : ""}</div><div class="ts-extra-sub">${esc(u.quotaNote || "")}</div></div>`).join("");

  const dlBar = $("tsLiveTelemetryBar");
  const st = cat.statsSummary;
  if (dlBar && st) {
    const assetHtml = (st.releaseAssets || []).slice(0, 4).map(([name, cnt, url]) => `<a class="ts-act" href="${esc(url)}" target="_blank" rel="noopener">${esc(name)} (${cnt})</a>`).join("");
    dlBar.innerHTML = `<span><strong>${Number(st.allTimeCalls || 0).toLocaleString("en-US")}</strong> 累计免费调用</span><span><strong>${esc(st.allTimeTokensLabel || "0")}</strong> 免费 Token</span><span><strong>¥${st.allTimeSavedCny || 0}</strong> 估算已省</span><span><strong>${st.totalDownloads || 0}</strong> 发布与报表下载${st.latestReleaseTag ? ` (${esc(st.latestReleaseTag)})` : ""}</span>${assetHtml}`;
  }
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
    renderCatalog(false);
  });
  $("tsViewSwitch").addEventListener("click", (e) => {
    const b = e.target.closest("[data-view]");
    if (!b) return;
    state.view = b.dataset.view;
    $("tsViewSwitch").querySelectorAll(".ts-vbtn").forEach((el) => el.classList.toggle("active", el === b));
    renderCatalog(false);
  });
  $("tsSearch").addEventListener("input", (e) => {
    state.search = e.target.value || "";
    renderCatalog(false);
  });
  $("tsRegionPills").addEventListener("click", (e) => {
    const b = e.target.closest("[data-region]");
    if (!b) return;
    state.region = b.dataset.region;
    $("tsRegionPills").querySelectorAll(".ts-pill").forEach((el) => el.classList.toggle("active", el === b));
    renderCatalog(false);
  });
  $("tsTierPills").addEventListener("click", (e) => {
    const b = e.target.closest("[data-tier]");
    if (!b) return;
    state.tier = b.dataset.tier;
    $("tsTierPills").querySelectorAll(".ts-pill").forEach((el) => el.classList.toggle("active", el === b));
    renderCatalog(false);
  });
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    copyText(b.dataset.copy, b.dataset.copy);
  });
}

function init() {
  bindEvents();
  const rawInline = window.__TS_DATA__;
  if (rawInline && typeof rawInline === "object") {
    try {
      state.catalog = inflateCompactCatalog(rawInline);
      renderCatalog(true);
      requestAnimationFrame(renderBelowFold);
    } catch (err) {
      $("tsCatalogRoot").innerHTML = `<div class="ts-card">解析免费模型目录失败：${esc(err.message)}</div>`;
    }
  }
}

init();
})();

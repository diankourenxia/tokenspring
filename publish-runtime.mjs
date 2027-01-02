#!/usr/bin/env node
/**
 * Publish TokenSpring Free Model Showcase & MCP Hub to WodeApp Runtime
 * Target URL: https://tokenspring.wodeapp.cn
 *
 * Performance Architecture (Zero-Waterfall Single-Bundle):
 *   - Deduplicates and compacts the sanitized public catalog (105 KB -> ~11 KB, 9x smaller)
 *   - Pre-renders above-the-fold KPIs, scenario tabs, and timestamp into static HTML
 *   - Inlines minified CSS + compact JSON + JS directly into the single imported HTML
 *     (~62 KB raw / ~16 KB gzipped — well under WodeApp's 128 KB budget!)
 *   - Eliminates ALL 3 cross-origin Aliyun OSS hops (DNS/TLS + CSS + JS + catalog fetch)
 *   - Auto-warms /runtime-server/api/runtime/config immediately after publish
 *
 * Usage:
 *   node publish-runtime.mjs --dry-run
 *   node publish-runtime.mjs --publish
 */

import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { resolve } from "node:path";

const root = import.meta.dirname;
const webDir = resolve(root, "runtime-web");
const origin = "https://wodeapp.cn";
const TARGET_SUBDOMAIN = "tokenspring";
const TARGET_NAME = "tokenspring";

const args = new Set(process.argv.slice(2));
const doPublish = args.has("--publish");
const dryRun = args.has("--dry-run") || !doPublish;

function minifyCss(css) {
  return css
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/\s+/g, " ")
    .replace(/\s*([{}:;,>])\s*/g, "$1")
    .replace(/;}/g, "}")
    .trim();
}

function checkRuntimeStandards(text, label) {
  const allowed = new Set([0, 2, 4, 8, 12, 16, 20, 24, 32, 40, 48, 56, 64]);
  const violations = [];
  if (/data:(?:image\/(?!svg\+xml)|video\/|audio\/)/i.test(text)) violations.push("embedded media");
  if (/\b(?:sk_(?:live|test)_|sk-or-v1-|sk-bl-|sk-orca-|nvapi-|gsk_|mstrl_|cfut_|rc_live_|vaaya_|ifu_|rl_|ak_|op-)|BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY/i.test(text)) {
    violations.push("secret key detected");
  }
  if (/127\.0\.0\.1:(?:3000|4100)|localhost:(?:3000|4100)|\/llmserver\b/i.test(text)) violations.push("forbidden local runtime api");
  if (/backdrop-filter\s*:\s*[^;{]*blur|\bbackdrop-blur\b|\btransition\s*:\s*all\b|\btransition-all\b|\bbg-white\b/i.test(text)) {
    violations.push("banned css rule");
  }
  if (/class\s*=\s*["'][^"']*\bmodal\b/i.test(text)) violations.push("homemade .modal class");
  if (/(?:class\s*=\s*["'][^"']*\btoast\b|id\s*=\s*["']toast["'])/i.test(text)) violations.push("homemade toast");

  const spacingRe = /(?:padding|margin)(?:-(?:top|right|bottom|left|inline|block))?\s*:\s*([^;{}]+)|(?:row-|column-)?gap(?:-(?:x|y))?\s*:\s*([^;{}]+)/gi;
  const pxRe = /(\d+(?:\.\d+)?)px/g;
  let m;
  while ((m = spacingRe.exec(text))) {
    const raw = m[1] || m[2] || "";
    pxRe.lastIndex = 0;
    let p;
    while ((p = pxRe.exec(raw))) {
      const n = Number(p[1]);
      if (!allowed.has(n)) violations.push(`non-grid spacing ${n}px in ${m[0].trim()}`);
    }
  }
  const fontRe = /font-size\s*:\s*(\d+(?:\.\d+)?)px/gi;
  let f;
  while ((f = fontRe.exec(text))) {
    const n = Number(f[1]);
    if (n < 12) violations.push(`font-size ${n}px < 12px`);
  }
  if (violations.length) {
    throw new Error(`[${label}] runtimePageStandards failed: ${violations.join("; ")}`);
  }
}

function loadApiKey() {
  const cfgPath = resolve(homedir(), ".wodeapp/config.json");
  const config = JSON.parse(readFileSync(cfgPath, "utf8"));
  if (!config.apiKey) throw new Error("missing apiKey in ~/.wodeapp/config.json");
  return config.apiKey;
}

function buildCompactCatalogBundle() {
  const py = `
import json, sys
sys.path.insert(0, ${JSON.stringify(root)})
import agent_quotas, analytics_engine, pool_store, mcp_server

raw = pool_store.build_free_model_catalog(include_markdown=False)
ag_sum = agent_quotas.get_agent_pool_summary()
an_7d = analytics_engine.compute_call_analytics(days=7, include_github=True)
an_sum = an_7d.get("summary") or {}
dl_sum = an_7d.get("downloads") or {}
tag_codes = ["coding", "reasoning", "fast", "vision", "giant", "longctx"]

def pack_model(m):
    mask = 0
    for i, t in enumerate(tag_codes):
        if t in (m.get("tags") or []):
            mask |= (1 << i)
    short = "" if m.get("humanName") == m.get("id") else (m.get("humanName") or "")
    return [m["id"], short, m["tier"], m.get("family") or "other", mask]

packed_platforms = []
scenario_counts = {"": 0, "strong": 0, "coding": 0, "reasoning": 0, "cn": 0, "giant": 0, "vision": 0}
for pl in raw.get("platforms") or []:
    flags = (1 if pl.get("cnDirect") else 0) | (2 if pl.get("isKeyless") else 0) | (4 if pl.get("quotaMode") == "tokens" else 0)
    active = pl.get("activeModels") or []
    for m in active:
        tags = m.get("tags") or []
        scenario_counts[""] += 1
        if m.get("tier") == "S": scenario_counts["strong"] += 1
        if "coding" in tags: scenario_counts["coding"] += 1
        if "reasoning" in tags: scenario_counts["reasoning"] += 1
        if pl.get("cnDirect"): scenario_counts["cn"] += 1
        if "giant" in tags: scenario_counts["giant"] += 1
        if "vision" in tags or "longctx" in tags: scenario_counts["vision"] += 1
    packed_platforms.append([
        pl["providerId"],
        pl["name"],
        flags,
        pl["regionLabel"],
        pl["portalUrl"],
        pl["rpmLimit"],
        pl["quotaNote"],
        [pack_model(m) for m in active],
        [pack_model(m) for m in (pl.get("filteredModels") or []) if m.get("tier") == "B"],
        pl.get("estRemainingTokensLabel") or "",
        int(pl.get("dailyLimit") or 0),
    ])

compact = {
    "t": raw.get("generatedAt"),
    "s": raw.get("summary"),
    "p": packed_platforms,
    "u": [[u["name"], 1 if u.get("cnDirect") else 0, u["regionLabel"], u.get("portalUrl") or "", u.get("quotaNote") or ""] for u in (raw.get("unclaimedPresets") or [])[:10]],
    "r": [[r["providerId"], r["name"], r["reason"]] for r in (raw.get("retiredProviders") or [])],
    "mt": [[t["name"], t["description"]] for t in mcp_server.TOOLS],
    "ag": [int(ag_sum.get("enabledCount") or 0), int(ag_sum.get("agentPoolTokens") or 0), str(ag_sum.get("agentPoolTokensLabel") or "0 Tok")],
    "st": [
        int(an_sum.get("allTimeCalls") or 0),
        str(an_sum.get("allTimeTokensLabel") or "0"),
        float(an_sum.get("allTimeSavedCny") or 0),
        int(dl_sum.get("totalDownloads") or 0),
        int(dl_sum.get("githubReleaseDownloads") or 0),
        str(dl_sum.get("latestReleaseTag") or ""),
        [[a["name"], int(a["downloads"]), a["url"]] for a in (dl_sum.get("releaseAssets") or [])[:6]],
    ],
    "ep": [
        ["GitHub 开源仓库", mcp_server.GIT_REPO_URL],
        ["OpenAI 兼容网关", "http://127.0.0.1:8789/v1"],
        ["OpenAI 对话接口", "POST http://127.0.0.1:8789/v1/chat/completions"],
        ["Anthropic 协议接口", "POST http://127.0.0.1:8789/v1/messages"],
        ["MCP HTTP 端点 (JSON-RPC 2.0)", "POST http://127.0.0.1:8789/mcp"],
        ["MCP 工具清单", "GET http://127.0.0.1:8789/api/mcp/tools"],
        ["MCP Stdio 启动命令", "python3 mcp_server.py"],
        ["省钱战报卡片 (JSON/SVG)", "GET http://127.0.0.1:8789/api/stats/savings-card?format=svg"],
        ["调用与下载统计中心 API", "GET http://127.0.0.1:8789/api/stats/overview?days=7"],
        ["统计报表一键下载 (CSV/JSON/MD)", "GET http://127.0.0.1:8789/api/stats/export?format=csv&days=7"],
        ["本机 Agent 免费额度台账", "GET http://127.0.0.1:8789/api/agents/quotas"],
        ["免费模型图鉴 API", "GET http://127.0.0.1:8789/api/models/catalog?format=md"],
        ["实时免费 Token 嗅探流 (SSE)", "GET http://127.0.0.1:8789/api/sniffer/stream"],
        ["模型质量分级审计", "GET http://127.0.0.1:8789/api/quality/audit"],
        ["持续免费模型发掘状态", "GET http://127.0.0.1:8789/api/discovery/status"],
        ["AI Agent 自动发现清单", "GET http://127.0.0.1:8789/llms.txt"],
        ["虚拟路由", "auto:free | auto:strong | auto:cn-free | auto:agent"],
    ],
}
meta = {
    "generatedAt": raw.get("generatedAt"),
    "summary": raw.get("summary"),
    "agentSummary": ag_sum,
    "analyticsSummary": an_sum,
    "downloadSummary": dl_sum,
    "familyCount": len(raw.get("families") or []),
    "scenarioCounts": scenario_counts,
}
print(json.dumps({"compact": compact, "meta": meta}, ensure_ascii=False, separators=(",", ":")))
`;
  const parsed = JSON.parse(execSync("python3 -", { input: py, encoding: "utf8" }).trim());
  const compactJson = JSON.stringify(parsed.compact)
    .replace(/<\//g, "<\\/")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
  checkRuntimeStandards(compactJson, "compact-catalog.json");
  return { compactJson, meta: parsed.meta };
}

function buildSsrFragments(meta) {
  const sum = meta.summary || {};
  const ag = meta.agentSummary || {};
  const an = meta.analyticsSummary || {};
  const dl = meta.downloadSummary || {};
  const sc = meta.scenarioCounts || {};
  const timeStr = String(meta.generatedAt || "").replace("T", " ").slice(0, 19);
  const apiTok = Number(sum.tokenPoolRemaining || 0);
  const agTok = Number(ag.agentPoolTokens || 0);
  const combTok = apiTok + agTok;
  const fmtTok = (n) => (n >= 1e8 ? `${(n / 1e8).toFixed(2).replace(/\.?0+$/, "")}亿` : (n >= 1e5 ? `${Math.round(n / 1e4).toLocaleString("en-US")}万` : `${Math.round(n / 1e3)}K`));
  const heroTok = combTok > 0 ? `${fmtTok(combTok)} Tok` : (sum.tokenPoolRemainingLabel || "0 Tok").replace(/^≈\s*/, "");
  const tokLbl = combTok > 0 ? `≈ ${heroTok}` : (sum.tokenPoolRemainingLabel || "0 Tok");
  const callDailyFmt = Number(sum.callPoolDaily || 0).toLocaleString("en-US");
  const heroCall = `${callDailyFmt} 次/日`;
  const totalQuotaLbl = `${tokLbl} + ${heroCall}`;
  const kpiHtml =
    `<div class="ts-kpi k-gold"><div class="ts-kpi-lbl">Token + Agent 免费池</div><div class="ts-kpi-val">${tokLbl}</div><div class="ts-kpi-sub">${sum.tokenPoolCount || 0} 家按量 API + ${ag.enabledCount || 0} 个本机 Agent（${ag.agentPoolTokensLabel || "0 Tok"}）</div></div>` +
    `<div class="ts-kpi k-cobalt"><div class="ts-kpi-lbl">按次免费池（RPD）</div><div class="ts-kpi-val">${callDailyFmt} 次/日</div><div class="ts-kpi-sub">${sum.callPoolCount || 0} 家按次 · 参考 ${sum.callPoolEstRemainingTokensLabel || "—"}</div></div>` +
    `<div class="ts-kpi"><div class="ts-kpi-lbl">S / A 级免费模型</div><div class="ts-kpi-val">${sum.activeModelCount || 0} 个</div><div class="ts-kpi-sub">S 旗舰 ${sum.sTierModelCount || 0} · A 主力 ${sum.aTierModelCount || 0} · ${sum.platformCount || 0} 家平台</div></div>` +
    `<div class="ts-kpi"><div class="ts-kpi-lbl">实测调用 / 发布下载</div><div class="ts-kpi-val">${Number(an.allTimeCalls || 0).toLocaleString("en-US")} 次</div><div class="ts-kpi-sub">累计 ${an.allTimeTokensLabel || "0"} Tok（省 ¥${an.allTimeSavedCny || 0}）· 下载 ${dl.totalDownloads || 0} 次</div></div>`;
  const scenarios = [
    ["", "全部用途"],
    ["coding", "写代码 / Agent"],
    ["reasoning", "深度推理"],
    ["giant", "超大参数 120B+"],
    ["vision", "视觉与长文"],
  ];
  const scHtml = scenarios
    .map(([id, name]) => `<button class="ts-sc${id === "" ? " active" : ""}" type="button" data-sc="${id}"><span class="ts-sc-dot"></span><span>${name}</span><span class="ts-sc-cnt">${sc[id] || 0}</span></button>`)
    .join("");
  return { timeStr, totalQuotaLbl, heroTok, heroCall, kpiHtml, scHtml };
}

async function mainApi(apiKey, path, method = "GET", body = undefined) {
  let lastErr = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await fetch(`${origin}/mainserver/api/json-schema${path}`, {
        method,
        headers: {
          "content-type": "application/json",
          "X-API-Key": apiKey,
          "User-Agent": "Mozilla/5.0",
          "Connection": "close",
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const text = await response.text();
      let payload = {};
      try {
        payload = JSON.parse(text);
      } catch {
        payload = { error: text.slice(0, 400) };
      }
      if (!response.ok) {
        throw new Error(`${method} ${path} ${response.status}: ${payload.error || payload.message || text.slice(0, 300)}`);
      }
      return payload;
    } catch (err) {
      lastErr = err;
      if (attempt < 2) await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
    }
  }
  throw lastErr;
}

async function run() {
  const rawHtml = readFileSync(resolve(webDir, "index.html"), "utf8");
  const rawCss = readFileSync(resolve(webDir, "styles.css"), "utf8");
  const rawJs = readFileSync(resolve(webDir, "app.js"), "utf8");
  const { compactJson, meta } = buildCompactCatalogBundle();
  const { timeStr, totalQuotaLbl, heroTok, heroCall, kpiHtml, scHtml } = buildSsrFragments(meta);

  checkRuntimeStandards(rawHtml, "runtime-web/index.html");
  checkRuntimeStandards(rawCss, "runtime-web/styles.css");
  checkRuntimeStandards(rawJs, "runtime-web/app.js");

  const minCss = minifyCss(rawCss);
  const inlineJs = rawJs.replace(/<\/script>/gi, "<\\/script>");

  // Self-contained zero-waterfall HTML: zero external OSS requests, single valid <script> tag (zero CustomCode parse errors), instant 0ms first paint!
  const bundledHtml = rawHtml
    .replace('<link rel="stylesheet" href="./styles.css" />', `<style>${minCss}</style>`)
    .replace("__INITIAL_TOTAL_QUOTA__", totalQuotaLbl)
    .replace("__INITIAL_HERO_TOK__", heroTok)
    .replace("__INITIAL_HERO_CALL__", heroCall)
    .replace("__INITIAL_TIME__", timeStr)
    .replace("__INITIAL_KPI_HTML__", kpiHtml)
    .replace("__INITIAL_SCENARIOS_HTML__", scHtml)
    .replace('<script type="module" src="./app.js"></script>', `<script>window.__TS_DATA__=${compactJson};${inlineJs}</script>`);

  checkRuntimeStandards(bundledHtml, "bundledHtml");
  const totalBytes = Buffer.byteLength(bundledHtml, "utf8");
  if (totalBytes > 120000) {
    throw new Error(`Bundled HTML (${totalBytes}B) exceeded 120KB fast-load budget!`);
  }

  if (dryRun) {
    process.stdout.write(
      `DRY-RUN OK (Zero-Waterfall Single Bundle): total=${totalBytes}B (css=${minCss.length}B, js=${inlineJs.length}B, compactCatalog=${compactJson.length}B)\n` +
      `Run "node publish-runtime.mjs --publish" to deploy https://${TARGET_SUBDOMAIN}.wodeapp.cn\n`
    );
    return;
  }

  const apiKey = loadApiKey();
  const listRes = await mainApi(apiKey, "/projects", "GET");
  const projects = listRes.data || [];
  let project = projects.find((p) => p.subdomain === TARGET_SUBDOMAIN || p.slug === TARGET_SUBDOMAIN || p.name === TARGET_NAME);

  if (!project) {
    const created = await mainApi(apiKey, "/projects", "POST", {
      name: TARGET_NAME,
      description: "算力泉 TokenSpring · 免费大模型全景图鉴、MCP 双协议接入、暴露路径与 GitHub 开源中心",
    });
    project = created.data;
    process.stdout.write(`Created project id=${project.id} slug=${project.slug}\n`);
  } else {
    process.stdout.write(`Reusing project id=${project.id} subdomain=${project.subdomain || project.slug}\n`);
  }

  const detail = (await mainApi(apiKey, `/projects/${project.id}`, "GET")).data;
  const homePage = (detail.pages || []).find((p) => p.path === "/") || detail.pages?.[0];
  if (!homePage) throw new Error("Project has no home page");

  const imported = await mainApi(apiKey, `/projects/${project.id}/pages/${homePage.id}/import-html`, "POST", {
    html: bundledHtml,
    title: "算力泉 TokenSpring · 免费大模型全景图鉴与 MCP 接入中心",
  });
  process.stdout.write(`Imported Zero-Waterfall HTML (${imported.meta?.byteLength || totalBytes} bytes, 0 external OSS hops)\n`);

  const published = await mainApi(apiKey, `/publish/${project.id}`, "POST", {
    releaseNotes: "算力泉 TokenSpring 升级：直观免费 Token 折算显示、S/A/B 三级强对比分层图鉴、AI 编辑器与 API 实时嗅探",
  });
  const liveSub = published.data?.subdomain || project.subdomain || project.slug || TARGET_SUBDOMAIN;
  const liveOrigin = `https://${liveSub}.wodeapp.cn`;
  process.stdout.write(`LIVE: ${liveOrigin} (version ${published.data?.version})\n`);

  // Warm published config cache so the very first visitor hits cached=true (~150ms)
  try {
    const t0 = Date.now();
    const warm = await fetch(`${liveOrigin}/runtime-server/api/runtime/config?slim=1&path=%2F`, {
      headers: { "User-Agent": "Mozilla/5.0", "X-Subdomain-Project": liveSub, "Connection": "close" },
    });
    await warm.text();
    process.stdout.write(`Cache warmed: HTTP ${warm.status} in ${Date.now() - t0}ms\n`);
  } catch (err) {
    process.stdout.write(`Cache warm skipped: ${err.message}\n`);
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});

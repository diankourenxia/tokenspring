#!/usr/bin/env node
/**
 * Publish TokenSpring Free Model Showcase & MCP Hub to WodeApp Runtime
 * Target URL: https://tokenspring.wodeapp.cn
 *
 * Exports a strictly sanitized public catalog snapshot (zero API keys, zero personal
 * account IDs, zero private usage stats), validates against WodeApp Runtime standards,
 * uploads JSON/CSS/JS to China OSS (assets.wodeapp.cn), imports HTML, and publishes.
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

function isChinaAssetHost(host) {
  return host === "assets.wodeapp.cn" || host.endsWith(".aliyuncs.com");
}

function checkRuntimeStandards(text, label) {
  const allowed = new Set([0, 2, 4, 8, 12, 16, 20, 24, 32, 40, 48, 56, 64]);
  const violations = [];
  if (/data:(?:image\/(?!svg\+xml)|video\/|audio\/)/i.test(text)) violations.push("embedded media");
  if (/\b(?:sk_(?:live|test)_|sk-or-v1-|nvapi-|gsk_|mstrl_|cfut_|rc_live_|vaaya_)|BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY/i.test(text)) {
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

function buildPublicCatalogJson() {
  const py = `
import json, sys
sys.path.insert(0, ${JSON.stringify(root)})
import pool_store, mcp_server

raw = pool_store.build_free_model_catalog(include_markdown=False)

# Strictly sanitize: strip accountId, personal remaining counts, lastError, or any private fields
pub_platforms = []
for pl in raw.get("platforms") or []:
    pub_platforms.append({
        "providerId": pl["providerId"],
        "name": pl["name"],
        "cnDirect": bool(pl["cnDirect"]),
        "isKeyless": bool(pl["isKeyless"]),
        "regionLabel": pl["regionLabel"],
        "tierBadge": pl["tierBadge"],
        "portalUrl": pl["portalUrl"],
        "defaultModel": pl["defaultModel"],
        "dailyLimit": pl["dailyLimit"],
        "rpmLimit": pl["rpmLimit"],
        "quotaNote": pl["quotaNote"],
        "activeModels": pl["activeModels"],
        "filteredModels": pl["filteredModels"],
        "sCount": pl["sCount"],
        "aCount": pl["aCount"],
    })

pub_families = []
for fam in raw.get("families") or []:
    pub_families.append({
        "family": fam["family"],
        "familyLabel": fam["familyLabel"],
        "familyDesc": fam["familyDesc"],
        "platformCount": fam["platformCount"],
        "modelCount": fam["modelCount"],
        "sCount": fam["sCount"],
        "aCount": fam["aCount"],
        "models": [
            {
                "id": m["id"],
                "humanName": m["humanName"],
                "family": m["family"],
                "familyLabel": m["familyLabel"],
                "tags": m["tags"],
                "tagline": m["tagline"],
                "tier": m["tier"],
                "isDefault": bool(m["isDefault"]),
                "callModel": m["callModel"],
                "providerId": m["providerId"],
                "providerName": m["providerName"],
                "cnDirect": bool(m["cnDirect"]),
                "isKeyless": bool(m["isKeyless"]),
                "rpmLimit": m["rpmLimit"],
            }
            for m in (fam.get("models") or [])
        ],
    })

out = {
    "generatedAt": raw.get("generatedAt"),
    "gitRepo": mcp_server.GIT_REPO_URL,
    "publicShowcaseUrl": mcp_server.PUBLIC_SHOWCASE_URL,
    "minModelQualityTier": raw.get("minModelQualityTier"),
    "summary": raw.get("summary"),
    "families": pub_families,
    "platforms": pub_platforms,
    "unclaimedPresets": raw.get("unclaimedPresets") or [],
    "retiredProviders": raw.get("retiredProviders") or [],
    "mcpTools": [{"name": t["name"], "description": t["description"]} for t in mcp_server.TOOLS],
    "endpoints": [
        {"label": "GitHub 开源仓库", "value": mcp_server.GIT_REPO_URL},
        {"label": "OpenAI 兼容网关", "value": "http://127.0.0.1:8789/v1"},
        {"label": "OpenAI 对话接口", "value": "POST http://127.0.0.1:8789/v1/chat/completions"},
        {"label": "Anthropic 协议接口", "value": "POST http://127.0.0.1:8789/v1/messages"},
        {"label": "MCP HTTP 端点 (JSON-RPC 2.0)", "value": "POST http://127.0.0.1:8789/mcp"},
        {"label": "MCP 工具清单", "value": "GET http://127.0.0.1:8789/api/mcp/tools"},
        {"label": "MCP Stdio 启动命令", "value": "python3 mcp_server.py"},
        {"label": "免费模型图鉴 JSON / Markdown", "value": "GET http://127.0.0.1:8789/api/models/catalog?format=md"},
        {"label": "模型质量分级审计", "value": "GET http://127.0.0.1:8789/api/quality/audit"},
        {"label": "持续免费模型发掘状态", "value": "GET http://127.0.0.1:8789/api/discovery/status"},
        {"label": "AI Agent 自动发现清单", "value": "GET http://127.0.0.1:8789/llms.txt"},
        {"label": "虚拟路由：纯免费 / 旗舰 / 国内 / Agent", "value": "auto:free | auto:strong | auto:cn-free | auto:agent"},
    ],
}
print(json.dumps(out, ensure_ascii=False))
`;
  const text = execSync("python3 -", { input: py, encoding: "utf8" }).trim();
  // Verify valid JSON & zero secret patterns
  JSON.parse(text);
  checkRuntimeStandards(text, "public-catalog.json");
  return text;
}

async function chinaObjectUrl(proxyUrl) {
  let lastErr = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const redirected = await fetch(proxyUrl, {
        redirect: "manual",
        headers: { "User-Agent": "Mozilla/5.0", "Connection": "close" },
      });
      const location = redirected.headers.get("location") || "";
      const candidate = location.startsWith("https://") ? location : proxyUrl;
      const parsed = new URL(candidate);
      if (parsed.hostname.endsWith("wodeapp.ai") || parsed.hostname.includes("r2.cloudflarestorage.com")) {
        throw new Error(`refusing R2 host ${parsed.hostname}`);
      }
      parsed.search = "";
      if (!isChinaAssetHost(parsed.hostname)) {
        throw new Error(`asset host is not China storage: ${parsed.hostname}`);
      }
      return parsed.toString();
    } catch (err) {
      lastErr = err;
      if (attempt < 2) await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
    }
  }
  throw lastErr;
}

async function uploadBuffer(apiKey, bytes, filename, mime, subdomainProject) {
  const body = JSON.stringify({
    data: `data:${mime};base64,${bytes.toString("base64")}`,
    filename,
    preserveOriginal: true,
  });
  let lastErr = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await fetch(`${origin}/runtime-server/api/upload/file`, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "X-API-Key": apiKey,
          "x-subdomain-project": subdomainProject,
          "Connection": "close",
        },
        body,
      });
      const payload = await response.json().catch(() => ({}));
      if (response.ok && payload?.data?.url) {
        return await chinaObjectUrl(String(payload.data.url));
      }
      lastErr = new Error(payload?.detail || payload?.error || `upload ${filename} failed ${response.status}`);
    } catch (err) {
      lastErr = err;
    }
    if (attempt < 2) await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
  }
  throw lastErr;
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
  const catalogJson = buildPublicCatalogJson();

  checkRuntimeStandards(rawHtml, "runtime-web/index.html");
  checkRuntimeStandards(rawCss, "runtime-web/styles.css");
  checkRuntimeStandards(rawJs, "runtime-web/app.js");

  if (dryRun) {
    process.stdout.write(
      `DRY-RUN OK: html=${rawHtml.length}B, css=${rawCss.length}B, js=${rawJs.length}B, catalog=${catalogJson.length}B\n` +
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

  const subProject = project.slug || TARGET_SUBDOMAIN;
  const detail = (await mainApi(apiKey, `/projects/${project.id}`, "GET")).data;
  const homePage = (detail.pages || []).find((p) => p.path === "/") || detail.pages?.[0];
  if (!homePage) throw new Error("Project has no home page");

  const catalogUrl = await uploadBuffer(apiKey, Buffer.from(catalogJson, "utf8"), "tokenspring-catalog.json", "application/json", subProject);
  const cssUrl = await uploadBuffer(apiKey, Buffer.from(rawCss, "utf8"), "tokenspring-showcase.css", "text/css", subProject);
  const finalJs = rawJs.replaceAll("__CATALOG_JSON_URL__", catalogUrl);
  checkRuntimeStandards(finalJs, "finalJs");
  const jsUrl = await uploadBuffer(apiKey, Buffer.from(finalJs, "utf8"), "tokenspring-showcase.js", "text/javascript", subProject);

  process.stdout.write(`Uploaded Catalog -> ${catalogUrl}\nUploaded CSS     -> ${cssUrl}\nUploaded JS      -> ${jsUrl}\n`);

  const shellHtml = rawHtml
    .replace('<link rel="stylesheet" href="./styles.css" />', `<link rel="stylesheet" href="${cssUrl}" />`)
    .replace('<script type="module" src="./app.js"></script>', `<script type="module" src="${jsUrl}"></script>`);
  checkRuntimeStandards(shellHtml, "shellHtml");

  const imported = await mainApi(apiKey, `/projects/${project.id}/pages/${homePage.id}/import-html`, "POST", {
    html: shellHtml,
    title: "算力泉 TokenSpring · 免费大模型全景图鉴与 MCP 接入中心",
  });
  process.stdout.write(`Imported HTML (${imported.meta?.byteLength || shellHtml.length} bytes)\n`);

  const published = await mainApi(apiKey, `/publish/${project.id}`, "POST", {
    releaseNotes: "算力泉 TokenSpring 公开站首版：多色免费模型全景图鉴（19 平台 / 12 家族 / 6 场景 / 3 视图）+ MCP 双协议接入 + 暴露路径清单 + GitHub 仓库入口 + 付费避坑榜",
  });
  const liveSub = published.data?.subdomain || project.subdomain || project.slug || TARGET_SUBDOMAIN;
  process.stdout.write(`LIVE: https://${liveSub}.wodeapp.cn (version ${published.data?.version})\n`);
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});

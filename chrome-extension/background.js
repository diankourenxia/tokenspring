/* ============================================================================
 * TokenSpring (算力泉) Chrome Side Panel Extension — MV3 Service Worker
 * ----------------------------------------------------------------------------
 * Runs provider login & API-key claiming silently in background Chrome tabs
 * (`active: false`) so the user's current tab NEVER jumps away while the
 * Side Panel stays pinned persistently on Chrome's right edge.
 *
 * Hard Safety Rules:
 *   1. NEVER solves, clicks through, drags, or bypasses CAPTCHAs / sliders /
 *      Turnstile / reCAPTCHA / hCaptcha / Geetest / Aliyun baxia / Cloudflare.
 *      On detection, immediately pauses that provider in `captcha_required`.
 *   2. NEVER stores, prints, or persists plaintext API keys. Captured keys are
 *      posted directly to local http://127.0.0.1:8789/api/auth/quick and wiped.
 *   3. NEVER closes user-opened tabs; only closes tabs created by this extension.
 * ============================================================================ */

const API_BASE = "http://127.0.0.1:8789";
const SESSION_KEY = "ts_ext_rows_v1";
const HARVEST_ALARM_NAME = "ts_auto_harvest";
const HARVEST_CFG_KEY = "ts_harvest_cfg_v1";
const HARVEST_META_KEY = "ts_harvest_meta_v1";
const DEFAULT_HARVEST_CFG = { enabled: true, periodMinutes: 360 };

async function getHarvestConfig() {
  try {
    const res = await chrome.storage.local.get([HARVEST_CFG_KEY, HARVEST_META_KEY]);
    const cfg = { ...DEFAULT_HARVEST_CFG, ...(res[HARVEST_CFG_KEY] || {}) };
    cfg.periodMinutes = Math.max(60, Math.min(1440, Number(cfg.periodMinutes) || 360));
    cfg.enabled = Boolean(cfg.enabled);
    return { config: cfg, meta: res[HARVEST_META_KEY] || null };
  } catch {
    return { config: { ...DEFAULT_HARVEST_CFG }, meta: null };
  }
}

async function syncHarvestAlarm() {
  if (!chrome.alarms) return;
  const { config } = await getHarvestConfig();
  if (config.enabled) {
    chrome.alarms.create(HARVEST_ALARM_NAME, {
      delayInMinutes: Math.min(15, config.periodMinutes),
      periodInMinutes: config.periodMinutes,
    });
  } else {
    await chrome.alarms.clear(HARVEST_ALARM_NAME).catch(() => {});
  }
}

chrome.runtime.onInstalled.addListener(() => {
  if (chrome.sidePanel?.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
  syncHarvestAlarm().catch(() => {});
});

if (chrome.runtime.onStartup) {
  chrome.runtime.onStartup.addListener(() => {
    syncHarvestAlarm().catch(() => {});
  });
}

if (chrome.alarms?.onAlarm) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm?.name !== HARVEST_ALARM_NAME) return;
    (async () => {
      try {
        const { config } = await getHarvestConfig();
        if (!config.enabled) return;
        // Skip silently if local TokenSpring gateway is offline
        const h = await apiFetch("/health");
        if (!h?.ok) return;
        await handleAutoHarvestLoggedIn({ scheduled: true });
      } catch {}
    })();
  });
}

if (chrome.sidePanel?.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
}

// ── Session State (RAM-only via chrome.storage.session, zero secrets) ───────
async function loadRowMap() {
  try {
    const res = await chrome.storage.session.get(SESSION_KEY);
    return (res && typeof res[SESSION_KEY] === "object" && res[SESSION_KEY]) || {};
  } catch {
    return {};
  }
}

async function saveRowMap(map) {
  try {
    await chrome.storage.session.set({ [SESSION_KEY]: map });
  } catch {}
}

// Clean up tracked tab if user manually closes it
chrome.tabs.onRemoved.addListener(async (closedTabId) => {
  const map = await loadRowMap();
  let changed = false;
  for (const [pid, row] of Object.entries(map)) {
    if (row && row.tabId === closedTabId) {
      if (row.stage !== "authorized") {
        row.tabId = null;
        row.stage = "idle";
        row.statusHint = "对应后台标签页已关闭，可重新点击发码";
        changed = true;
      } else {
        row.tabId = null;
        changed = true;
      }
    }
  }
  if (changed) await saveRowMap(map);
});

// ── Local TokenSpring Gateway Helpers ───────────────────────────────────────
async function apiFetch(path, method = "GET", body = null) {
  const opts = { method, cache: "no-store", headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(`${API_BASE}${path}`, opts);
  const data = await resp.json();
  if (!resp.ok && data.ok === undefined) {
    throw new Error((data.error && data.error.message) || data.error || `HTTP ${resp.status}`);
  }
  return data;
}

let _cachedRecipes = null;
async function getRecipes(force = false) {
  if (_cachedRecipes && !force) return _cachedRecipes;
  try {
    const res = await apiFetch("/api/extension/recipes");
    if (res && Array.isArray(res.providers) && res.providers.length) {
      _cachedRecipes = res.providers.filter((r) => !r.retiredFree);
      return _cachedRecipes;
    }
  } catch {}
  try {
    const localUrl = chrome.runtime.getURL("recipes.json");
    const resp = await fetch(localUrl);
    const data = await resp.json();
    if (Array.isArray(data.providers)) {
      _cachedRecipes = data.providers.filter((r) => !r.retiredFree);
      return _cachedRecipes;
    }
  } catch {}
  return [];
}

async function getRecipe(providerId) {
  const list = await getRecipes();
  return list.find((r) => r.providerId === providerId) || null;
}

function recipeDomains(recipe) {
  const out = new Set();
  for (const u of [recipe.loginUrl, recipe.keyUrl]) {
    try {
      const host = new URL(u).hostname.toLowerCase();
      if (host) {
        out.add(host);
        const parts = host.split(".");
        if (parts.length >= 2) out.add(parts.slice(-2).join("."));
      }
    } catch {}
  }
  return Array.from(out);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForTabReady(tabId, timeoutMs = 12000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (t && t.status === "complete") {
        await sleep(900); // Allow SPA login forms to hydrate
        return t;
      }
    } catch {
      return null;
    }
    await sleep(300);
  }
  try {
    return await chrome.tabs.get(tabId);
  } catch {
    return null;
  }
}

async function tabStillAlive(tabId) {
  if (!tabId) return null;
  try {
    return await chrome.tabs.get(tabId);
  } catch {
    return null;
  }
}

async function runInTabFrames(tabId, func, args = []) {
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func,
      args,
    });
    return (results || []).map((r) => r.result).filter((v) => v !== undefined && v !== null);
  } catch (err) {
    return [{ __execError: String(err?.message || err) }];
  }
}

// ============================================================================
// Injected Page Functions (self-contained, executed inside target frames)
// ============================================================================

function pageInspectDom(sel) {
  const isVis = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") < 0.04) return false;
    const r = el.getBoundingClientRect();
    return r.width > 4 && r.height > 4;
  };
  const isInvite = (el) => {
    const txt = ((el.placeholder || "") + " " + (el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("aria-label") || "")).toLowerCase();
    return /邀请码|invite|referral|promo/.test(txt);
  };

  let hasPhone = false;
  let hasCode = false;
  let hasEmail = false;
  let hasQrCode = false;
  let captchaDetected = false;
  let captchaReason = "";
  let createKeyLabel = "";
  let submitLabel = "";

  const inputs = Array.from(document.querySelectorAll("input")).filter(isVis);
  for (const inp of inputs) {
    if (isInvite(inp)) continue;
    const type = (inp.type || "text").toLowerCase();
    const meta = ((inp.placeholder || "") + " " + (inp.name || "") + " " + (inp.id || "") + " " + (inp.autocomplete || "") + " " + (inp.getAttribute("aria-label") || "")).toLowerCase();
    if (type === "tel" || /手机|phone|mobile/.test(meta)) hasPhone = true;
    if (/验证码|verify|otp|sms|one-time-code|code/.test(meta) && !/邀请码/.test(meta)) hasCode = true;
    if (type === "email" || /邮箱|email|identifier/.test(meta)) hasEmail = true;
  }

  for (const s of (sel?.phoneInput || [])) {
    try {
      const el = document.querySelector(s);
      if (el && isVis(el) && !isInvite(el)) hasPhone = true;
    } catch {}
  }
  for (const s of (sel?.codeInput || [])) {
    try {
      const el = document.querySelector(s);
      if (el && isVis(el) && !isInvite(el)) hasCode = true;
    } catch {}
  }

  // QR code visual check
  const qrEls = document.querySelectorAll("canvas, img[src*='qr' i], img[alt*='二维码'], img[alt*='扫码'], [class*='qrcode' i] canvas, [class*='qrcode' i] img, [class*='qr-code' i] canvas, [class*='qr-code' i] img");
  for (const el of qrEls) {
    if (!isVis(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width >= 90 && r.width <= 340 && r.height >= 90 && r.height <= 340 && Math.abs(r.width - r.height) <= 45) {
      hasQrCode = true;
      break;
    }
  }

  // Strict CAPTCHA / human-verification detection (NEVER bypass!)
  const capChecks = [
    ["iframe[src*='challenges.cloudflare.com'], .cf-turnstile, #cf-turnstile", "Cloudflare Turnstile 验证"],
    ["iframe[src*='recaptcha'], .g-recaptcha", "reCAPTCHA 人机验证"],
    ["iframe[src*='hcaptcha'], .h-captcha", "hCaptcha 人机验证"],
    [".geetest_panel, .geetest_popup_box, .geetest_holder, [class*='geetest_']", "极验滑块/点选验证"],
    [".yidun_popup, .yidun_modal, [class*='yidun_popup'], [class*='yidun_']", "网易易盾人机点选/滑块验证"],
    ["#nc_1_n1z, .nc-container, .baxia-dialog, #baxia-dialog-content, .sufei-dialog", "阿里云安全滑块验证"],
    ["#tcaptcha_transform, iframe[src*='tcaptcha'], iframe[src*='captcha.qq.com']", "腾讯安全验证码"],
    ["[class*='captcha-modal' i], [class*='verify-slider' i], [class*='slide-verify' i]", "图形/滑块安全验证"],
  ];
  for (const [css, reason] of capChecks) {
    try {
      const el = document.querySelector(css);
      if (el && isVis(el)) {
        captchaDetected = true;
        captchaReason = reason;
        break;
      }
    } catch {}
  }
  if (!captchaDetected) {
    const bodyTxt = (document.body?.innerText || "").slice(0, 2200);
    if (/请完成安全验证|请依次点击|向右滑动完成验证|按住滑块拖动|拖动下方滑块|点击依次选择|Verify you are human|Checking your browser/i.test(bodyTxt)) {
      captchaDetected = true;
      captchaReason = "官网弹出安全/人机验证";
    }
  }

  // Check buttons
  const createTexts = (sel?.createKeyBtnText || []).map((t) => String(t).toLowerCase());
  const submitTexts = (sel?.submitBtnText || ["登录", "立即登录", "注册", "Sign in", "Continue"]).map((t) => String(t).toLowerCase());
  const btns = Array.from(document.querySelectorAll("button, a[role='button'], [role='button'], input[type='submit']")).filter(isVis);
  for (const b of btns) {
    const t = (b.innerText || b.value || "").trim().toLowerCase();
    if (!t || t.length > 40) continue;
    if (!createKeyLabel && createTexts.some((k) => t.includes(k))) createKeyLabel = (b.innerText || b.value || "").trim();
    if (!submitLabel && submitTexts.some((k) => t === k || t.includes(k))) submitLabel = (b.innerText || b.value || "").trim();
  }

  return {
    href: location.href,
    title: document.title || "",
    hasPhone,
    hasCode,
    hasEmail,
    hasQrCode,
    captchaDetected,
    captchaReason,
    createKeyLabel,
    submitLabel,
  };
}

function pageTickAgreement() {
  const isVis = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 3 && r.height > 3;
  };
  const agreeRe = /同意|协议|条款|隐私|agree|terms|privacy|policy/i;
  let ticked = 0;

  // 1. Native & custom AntD / Arco / Element checkbox inputs (including opacity:0 inside visible wrapper!)
  for (const cb of document.querySelectorAll("input[type='checkbox']")) {
    if (cb.checked) continue;
    const wrap = cb.closest(".ant-checkbox-wrapper, .arco-checkbox, .el-checkbox, label, div, form") || cb.parentElement;
    if (!wrap || !isVis(wrap)) continue;
    const txt = (wrap.innerText || "").trim();
    if (!agreeRe.test(txt) && txt.length > 0) continue;
    try {
      const box = cb.closest(".ant-checkbox, .arco-checkbox-icon, .el-checkbox__input") || cb;
      box.click();
      if (!cb.checked) {
        cb.checked = true;
        cb.dispatchEvent(new Event("change", { bubbles: true }));
        cb.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (cb.checked) ticked++;
    } catch {}
  }

  // 2. ARIA custom checkboxes (Radix / custom React)
  if (!ticked) {
    for (const el of document.querySelectorAll("[role='checkbox']")) {
      if (!isVis(el) || el.getAttribute("aria-checked") === "true") continue;
      const wrap = el.closest("label, div, form") || el.parentElement;
      const txt = (wrap?.innerText || "").trim();
      if (agreeRe.test(txt)) {
        try {
          el.click();
          ticked++;
        } catch {}
      }
    }
  }
  return { ticked };
}

function pageFillInput(kind, value, selectors) {
  const isVis = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") < 0.05) return false;
    const r = el.getBoundingClientRect();
    return r.width > 12 && r.height > 10;
  };
  const isInvite = (el) => {
    const txt = ((el.placeholder || "") + " " + (el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("aria-label") || "")).toLowerCase();
    return /邀请码|invite|referral|promo/.test(txt);
  };

  let target = null;
  for (const s of (selectors || [])) {
    try {
      const cand = Array.from(document.querySelectorAll(s)).find((el) => isVis(el) && !el.disabled && !el.readOnly && !isInvite(el));
      if (cand) { target = cand; break; }
    } catch {}
  }

  if (!target) {
    const inputs = Array.from(document.querySelectorAll("input")).filter((el) => isVis(el) && !el.disabled && !el.readOnly && !isInvite(el));
    for (const el of inputs) {
      const type = (el.type || "text").toLowerCase();
      if (["checkbox", "radio", "submit", "button", "hidden", "file"].includes(type)) continue;
      const meta = ((el.placeholder || "") + " " + (el.name || "") + " " + (el.id || "") + " " + (el.autocomplete || "") + " " + (el.getAttribute("aria-label") || "")).toLowerCase();
      if (kind === "phone" && (type === "tel" || /手机|phone|mobile/.test(meta))) { target = el; break; }
      if (kind === "code" && (/验证码|verify|otp|sms|one-time-code|code/.test(meta) || el.inputMode === "numeric")) { target = el; break; }
      if (kind === "key_name" && /名称|描述|备注|name|label/.test(meta)) { target = el; break; }
    }
  }
  if (!target) return { ok: false };

  try {
    target.focus();
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
    if (nativeSetter) nativeSetter.call(target, String(value));
    else target.value = String(value);
    target.dispatchEvent(new Event("input", { bubbles: true }));
    target.dispatchEvent(new Event("change", { bubbles: true }));
    target.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, key: "0" }));
    return { ok: true, placeholder: target.placeholder || "" };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function pageClickText(texts) {
  const isVis = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") < 0.05) return false;
    const r = el.getBoundingClientRect();
    return r.width > 8 && r.height > 8;
  };
  const wants = (texts || []).map((t) => String(t).trim().toLowerCase()).filter(Boolean);
  if (!wants.length) return { ok: false };

  const nodes = Array.from(document.querySelectorAll("button, a, [role='button'], [role='tab'], span, div")).filter((el) => {
    if (!isVis(el) || el.disabled || el.getAttribute("aria-disabled") === "true") return false;
    const cls = String(el.className || "") + " " + String(el.id || "");
    if (/captcha|turnstile|recaptcha|hcaptcha|geetest|yidun|baxia|slider|nc_/i.test(cls)) return false;
    if (el.closest?.(".yidun_popup, .geetest_panel, .baxia-dialog, .nc-container")) return false;
    const t = (el.innerText || el.value || "").trim();
    return t.length > 0 && t.length <= 36;
  });

  // Prefer exact text match first, then substring match, preferring <button>/[role='button']/[role='tab']
  const score = (el, want) => {
    const t = (el.innerText || el.value || "").trim().toLowerCase();
    const tag = el.tagName.toLowerCase();
    const isBtn = tag === "button" || tag === "a" || el.getAttribute("role") === "button" || el.getAttribute("role") === "tab";
    if (t === want) return isBtn ? 100 : 80;
    if (t.includes(want) && t.length <= want.length + 10) return isBtn ? 60 : 40;
    return 0;
  };

  let best = null;
  let bestScore = 0;
  for (const want of wants) {
    for (const el of nodes) {
      const s = score(el, want);
      if (s > bestScore) {
        bestScore = s;
        best = el;
      }
    }
    if (bestScore >= 80) break;
  }
  if (!best) return { ok: false };

  try {
    best.scrollIntoView({ block: "center", inline: "center" });
    best.click();
    return { ok: true, clickedText: (best.innerText || best.value || "").trim() };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function pageExtractKey(keyRegexStr) {
  if (!keyRegexStr) return { found: false };
  let re;
  try {
    re = new RegExp(keyRegexStr, "g");
  } catch {
    return { found: false };
  }
  const rejectMasked = (s) => !s || s.includes("*") || s.includes("•") || s.includes("…") || s.includes("...");
  const tryText = (txt) => {
    if (!txt) return "";
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(txt)) !== null) {
      const cand = (m[0] || "").trim();
      if (cand.length >= 18 && !rejectMasked(cand)) return cand;
    }
    return "";
  };

  // 1. Check inputs/textareas/code/pre/modals first (newly created key dialog!)
  for (const el of document.querySelectorAll("input, textarea, code, pre, [data-clipboard-text]")) {
    const v = el.getAttribute?.("data-clipboard-text") || el.value || el.innerText || "";
    const hit = tryText(v);
    if (hit) return { found: true, key: hit };
  }
  // 2. Check full visible page text
  const hit = tryText(document.body?.innerText || "");
  if (hit) return { found: true, key: hit };
  return { found: false };
}

// ============================================================================
// Multi-Provider Orchestration
// ============================================================================

async function inspectTab(tabId, recipe) {
  const tab = await tabStillAlive(tabId);
  if (!tab) return null;
  const frames = await runInTabFrames(tabId, pageInspectDom, [recipe.selectors || {}]);
  const valid = frames.filter((f) => f && !f.__execError);
  const merged = {
    hasPhone: valid.some((f) => f.hasPhone),
    hasCode: valid.some((f) => f.hasCode),
    hasEmail: valid.some((f) => f.hasEmail),
    hasQrCode: valid.some((f) => f.hasQrCode),
    captchaDetected: valid.some((f) => f.captchaDetected),
    captchaReason: (valid.find((f) => f.captchaReason) || {}).captchaReason || "",
    createKeyLabel: (valid.find((f) => f.createKeyLabel) || {}).createKeyLabel || "",
    submitLabel: (valid.find((f) => f.submitLabel) || {}).submitLabel || "",
  };

  const urlL = String(tab.url || "").toLowerCase();
  const loginPats = (recipe.loginUrlPatterns || []).map((p) => String(p).toLowerCase());
  const loggedPats = (recipe.loggedInUrlPatterns || []).map((p) => String(p).toLowerCase());
  const isOnLogin = loginPats.some((p) => urlL.includes(p));
  const isOnConsole = loggedPats.some((p) => urlL.includes(p)) && !isOnLogin;

  let stage = "need_login";
  if (merged.captchaDetected) {
    stage = "captcha_required";
  } else if (isOnConsole && !(merged.hasPhone || merged.hasCode || merged.hasQrCode || merged.hasEmail || (merged.submitLabel && !merged.createKeyLabel))) {
    stage = "logged_in";
  }

  return { tab, merged, stage };
}

async function openOrReuseProviderTab(recipe, existingRow) {
  // 1. Reuse existing tracked tab if still alive
  if (existingRow?.tabId) {
    const alive = await tabStillAlive(existingRow.tabId);
    if (alive) return { tabId: alive.id, owned: Boolean(existingRow.owned), reused: true };
  }

  // 2. Reuse an existing Chrome tab ONLY if already on exact keyUrl or loginUrlPatterns
  const targetUrl = recipe.keyUrl || recipe.loginUrl;
  const keyBase = String(targetUrl || "").split("#")[0].replace(/\/$/, "").toLowerCase();
  const loginPats = (recipe.loginUrlPatterns || []).map((p) => String(p).toLowerCase());
  const doms = recipeDomains(recipe);
  const allTabs = await chrome.tabs.query({});
  for (const t of allTabs) {
    const tu = String(t.url || "").toLowerCase();
    if (doms.some((d) => tu.includes(d)) && ((keyBase && tu.includes(keyBase)) || loginPats.some((lp) => tu.includes(lp)))) {
      return { tabId: t.id, owned: false, reused: true };
    }
  }

  // 3. Create SILENT background tab (active: false -> NEVER jumps user's current page!)
  const created = await chrome.tabs.create({ url: targetUrl, active: false });
  await waitForTabReady(created.id, 13000);
  return { tabId: created.id, owned: true, reused: false };
}

async function claimKeyFromTab(tabId, recipe, row, autoCreate = true) {
  const keyRegex = recipe.keyRegex || "";
  const sel = recipe.selectors || {};

  // Ensure tab is on keyUrl
  const tab = await tabStillAlive(tabId);
  if (!tab) return { ok: false, error: "标签页已关闭" };
  const keyBase = String(recipe.keyUrl || "").split("#")[0].replace(/\/$/, "").toLowerCase();
  if (recipe.keyUrl && !String(tab.url || "").toLowerCase().includes(keyBase)) {
    await chrome.tabs.update(tabId, { url: recipe.keyUrl });
    await waitForTabReady(tabId, 12000);
  }

  // Try extracting an already visible key
  const scanForKey = async () => {
    const res = await runInTabFrames(tabId, pageExtractKey, [keyRegex]);
    const hit = res.find((x) => x && x.found && x.key);
    return hit ? hit.key : "";
  };

  let rawKey = await scanForKey();

  // If no visible plaintext key, try clicking Create Key button + confirming modal
  if (!rawKey && autoCreate && (sel.createKeyBtnText || []).length) {
    const c1 = await runInTabFrames(tabId, pageClickText, [sel.createKeyBtnText]);
    if (c1.some((x) => x && x.ok)) {
      await sleep(1100);
      if ((sel.keyNameInput || []).length) {
        await runInTabFrames(tabId, pageFillInput, ["key_name", "TokenSpring-Free", sel.keyNameInput]);
        await sleep(300);
      }
      if ((sel.confirmCreateBtnText || []).length) {
        await runInTabFrames(tabId, pageClickText, [sel.confirmCreateBtnText]);
        await sleep(1600);
      }
      rawKey = await scanForKey();
    }
  }

  if (!rawKey) {
    // Check if page is still logged in or needs manual copy
    const info = await inspectTab(tabId, recipe);
    if (info?.stage === "captcha_required") {
      row.stage = "captcha_required";
      row.captchaDetected = true;
      row.captchaReason = info.merged.captchaReason || "检测到安全验证";
      row.statusHint = "官网弹出人机验证，点「去过验证」手动完成后自动入池";
    } else {
      row.stage = "logged_in";
      row.statusHint = "已登录密钥页但未读到明文 Key，点「看这页」新建或复制后粘入即可";
    }
    return { ok: false, stage: row.stage };
  }

  // Send key DIRECTLY to local TokenSpring gateway & wipe local variable immediately!
  let authRes;
  try {
    authRes = await apiFetch("/api/auth/quick", "POST", {
      providerId: recipe.providerId,
      apiKey: rawKey,
    });
  } finally {
    rawKey = ""; // Wipe plaintext key from memory
  }

  const r0 = (authRes.results || [])[0] || {};
  if (r0.ok || authRes.authorizedCount > 0) {
    const hl = r0.balanceHeadline || "已连通可用";
    row.stage = "authorized";
    row.captchaDetected = false;
    row.statusHint = `已自动领 Key 入池 · ${hl}`;
    row.authorizedResult = {
      ok: true,
      providerId: recipe.providerId,
      providerName: recipe.name,
      balanceHeadline: hl,
      latencyMs: r0.latencyMs || 0,
    };
    // Close ONLY if this extension opened the tab!
    if (row.owned && row.tabId) {
      try { await chrome.tabs.remove(row.tabId); } catch {}
      row.tabId = null;
    }
    return { ok: true, stage: "authorized", gatewayData: authRes };
  }

  row.stage = "error";
  row.statusHint = `已捕获密钥但校验暂未通过：${r0.detail || r0.error || "请稍后重试"}`;
  return { ok: false, stage: "error", gatewayData: authRes };
}

function sanitizeRow(pid, recipe, row) {
  return {
    providerId: pid,
    providerName: recipe?.name || row?.providerName || pid,
    badge: recipe?.badge || "",
    cnDirect: Boolean(recipe?.cnDirect),
    preferredMode: recipe?.preferredMode || "sms",
    supportedModes: recipe?.supportedModes || ["sms", "qr"],
    hasTab: Boolean(row?.tabId),
    stage: row?.stage || "idle",
    statusHint: row?.statusHint || "",
    phonePrefilled: Boolean(row?.phonePrefilled),
    smsSent: Boolean(row?.smsSent),
    hasQrCode: Boolean(row?.hasQrCode),
    captchaDetected: Boolean(row?.captchaDetected),
    captchaReason: row?.captchaReason || "",
    authorizedResult: row?.authorizedResult || null,
  };
}

async function handleMultiPrepare({ providerIds = [], phone = "", autoSendCode = true, autoAgree = true, keepExisting = false }) {
  const recipes = await getRecipes();
  const byId = Object.fromEntries(recipes.map((r) => [r.providerId, r]));
  const cleanIds = Array.from(new Set((providerIds || []).filter((id) => byId[id])));
  if (!cleanIds.length) return { ok: false, error: "请先勾选至少一家平台" };

  // Check already-live accounts on local gateway first
  let liveByPid = {};
  try {
    await apiFetch("/api/accounts/auto-import", "POST", {}).catch(() => {});
    const boot = await apiFetch("/api/bootstrap");
    for (const a of (boot.accounts || [])) {
      const bal = a.balanceInfo || {};
      if (a.enabled && (a.effectiveStatus === "healthy" || bal.isFreeAvailable)) {
        liveByPid[a.providerId] = a;
      }
    }
  } catch {}

  const map = await loadRowMap();
  if (!keepExisting) {
    for (const oldPid of Object.keys(map)) {
      if (!cleanIds.includes(oldPid)) {
        if (map[oldPid]?.owned && map[oldPid]?.tabId) {
          try { await chrome.tabs.remove(map[oldPid].tabId); } catch {}
        }
        delete map[oldPid];
      }
    }
  }

  const cleanPhone = String(phone || "").trim();
  let latestGateway = null;

  // Prepare each checked provider silently in background tabs (active: false!)
  for (const pid of cleanIds) {
    const recipe = byId[pid];
    if (liveByPid[pid]) {
      const hl = (liveByPid[pid].balanceInfo || {}).headline || "已连通可用";
      map[pid] = {
        providerId: pid,
        providerName: recipe.name,
        tabId: null,
        owned: false,
        stage: "authorized",
        statusHint: `本机已直连可用 · ${hl}`,
        authorizedResult: { ok: true, providerId: pid, providerName: recipe.name, balanceHeadline: hl },
      };
      continue;
    }

    try {
      const { tabId, owned } = await openOrReuseProviderTab(recipe, map[pid]);
      const row = {
        providerId: pid,
        providerName: recipe.name,
        tabId,
        owned,
        stage: "need_login",
        statusHint: "",
        phonePrefilled: false,
        smsSent: false,
        hasQrCode: false,
        captchaDetected: false,
        captchaReason: "",
        authorizedResult: null,
      };
      map[pid] = row;

      const info = await inspectTab(tabId, recipe);
      if (info?.stage === "logged_in") {
        const claimed = await claimKeyFromTab(tabId, recipe, row, true);
        if (claimed.gatewayData) latestGateway = claimed.gatewayData;
        if (row.stage === "authorized") continue;
      }

      if (info?.stage === "captcha_required") {
        row.stage = "captcha_required";
        row.captchaDetected = true;
        row.captchaReason = info.merged.captchaReason || "检测到官网人机/滑块验证";
        row.statusHint = `${row.captchaReason}，点「去过验证」手动完成`;
        continue;
      }

      const sel = recipe.selectors || {};
      if (autoAgree) {
        await runInTabFrames(tabId, pageTickAgreement, []);
      }

      if (cleanPhone) {
        let rPh = await runInTabFrames(tabId, pageFillInput, ["phone", cleanPhone, sel.phoneInput || []]);
        let filled = rPh.some((x) => x && x.ok);
        if (!filled) {
          // If site redirected to home page (e.g. ModelScope /home), open the Login/Register modal first!
          const rOpenLogin = await runInTabFrames(tabId, pageClickText, [["登录 / 注册", "登录/注册"]]);
          if (rOpenLogin.some((x) => x && x.ok)) {
            await sleep(1600);
          }
          const rTab = await runInTabFrames(tabId, pageClickText, [["短信登录", "验证码登录", "手机号登录", "手机验证码登录", "手机登录"]]);
          if (rTab.some((x) => x && x.ok)) {
            await sleep(750);
          }
          if (autoAgree) await runInTabFrames(tabId, pageTickAgreement, []);
          rPh = await runInTabFrames(tabId, pageFillInput, ["phone", cleanPhone, sel.phoneInput || []]);
          filled = rPh.some((x) => x && x.ok);
        }
        if (filled) {
          row.phonePrefilled = true;
          if (autoSendCode) {
            await sleep(250);
            const rSc = await runInTabFrames(tabId, pageClickText, [sel.sendCodeBtnText || ["获取验证码", "发送验证码"]]);
            const hit = (rSc.find((x) => x && x.ok) || {}).clickedText || "";
            if (hit) {
              row.smsSent = true;
              row.statusHint = `已后台填手机号并点击「${hit}」，收到短信直接填码`;
              await sleep(800);
            } else {
              row.statusHint = "手机号已后台填好，点「发码」获取短信";
            }
          } else {
            row.statusHint = "手机号与协议已后台填好，点「发码」";
          }
        }
      }

      // Re-inspect post-click (catches any CAPTCHA triggered after clicking Send Code!)
      const post = await inspectTab(tabId, recipe);
      if (post) {
        row.hasQrCode = post.merged.hasQrCode;
        if (post.stage === "captcha_required") {
          row.stage = "captcha_required";
          row.captchaDetected = true;
          row.captchaReason = post.merged.captchaReason || "触发安全滑块验证";
          row.statusHint = `${row.captchaReason}，点「去过验证」在左侧完成`;
        } else if (!row.statusHint) {
          row.statusHint = post.merged.hasQrCode
            ? "后台页已就绪（支持扫码，点「看这页」扫码后自动领 Key）"
            : "后台页已就绪，可填验证码或点「扫码」";
        }
      }
    } catch (err) {
      map[pid] = {
        providerId: pid,
        providerName: recipe.name,
        tabId: null,
        owned: false,
        stage: "error",
        statusHint: `后台打开失败：${String(err?.message || err).slice(0, 70)}`,
      };
    }
  }

  await saveRowMap(map);
  const rows = cleanIds.map((pid) => sanitizeRow(pid, byId[pid], map[pid]));
  return { ok: true, rows, gatewayData: latestGateway };
}

async function handleRowSendCode({ providerId, phone = "", autoAgree = true }) {
  const recipe = await getRecipe(providerId);
  if (!recipe) return { ok: false, error: "不支持该平台" };
  const map = await loadRowMap();
  const existing = map[providerId];
  if (!existing?.tabId || !(await tabStillAlive(existing.tabId))) {
    const prep = await handleMultiPrepare({
      providerIds: [providerId],
      phone,
      autoSendCode: true,
      autoAgree,
      keepExisting: true,
    });
    return { ok: prep.ok, row: (prep.rows || [])[0], error: prep.error, gatewayData: prep.gatewayData };
  }

  const row = existing;
  const tabId = row.tabId;
  const sel = recipe.selectors || {};
  if (autoAgree) await runInTabFrames(tabId, pageTickAgreement, []);
  const cleanPhone = String(phone || "").trim();
  if (cleanPhone) {
    let rPh = await runInTabFrames(tabId, pageFillInput, ["phone", cleanPhone, sel.phoneInput || []]);
    let filled = rPh.some((x) => x && x.ok);
    if (!filled) {
      const rOpenLogin = await runInTabFrames(tabId, pageClickText, [["登录 / 注册", "登录/注册"]]);
      if (rOpenLogin.some((x) => x && x.ok)) await sleep(1500);
      const rTab = await runInTabFrames(tabId, pageClickText, [["短信登录", "验证码登录", "手机号登录", "手机验证码登录", "手机登录"]]);
      if (rTab.some((x) => x && x.ok)) await sleep(700);
      if (autoAgree) await runInTabFrames(tabId, pageTickAgreement, []);
      rPh = await runInTabFrames(tabId, pageFillInput, ["phone", cleanPhone, sel.phoneInput || []]);
      filled = rPh.some((x) => x && x.ok);
    }
    if (filled) row.phonePrefilled = true;
  }
  await sleep(220);
  const rSc = await runInTabFrames(tabId, pageClickText, [sel.sendCodeBtnText || ["获取验证码", "发送验证码"]]);
  const hit = (rSc.find((x) => x && x.ok) || {}).clickedText || "";
  if (hit) {
    row.smsSent = true;
    row.statusHint = `已点击「${hit}」，收到短信直接填验证码`;
  } else {
    row.statusHint = "未匹配到发码按钮，点「看这页」在左侧确认";
  }
  await sleep(800);
  const post = await inspectTab(tabId, recipe);
  if (post?.stage === "captcha_required") {
    row.stage = "captcha_required";
    row.captchaDetected = true;
    row.captchaReason = post.merged.captchaReason || "安全滑块验证";
    row.statusHint = `${row.captchaReason}，点「去过验证」在左侧完成`;
  }
  await saveRowMap(map);
  return { ok: true, row: sanitizeRow(providerId, recipe, row) };
}

async function handleRowSubmitCode({ providerId, code = "", autoAgree = true }) {
  const cleanCode = String(code || "").trim();
  if (!cleanCode) return { ok: false, error: "请先输入验证码" };
  const recipe = await getRecipe(providerId);
  if (!recipe) return { ok: false, error: "不支持该平台" };
  const map = await loadRowMap();
  const row = map[providerId];
  if (!row?.tabId || !(await tabStillAlive(row.tabId))) {
    return { ok: false, error: "请先点上方「后台静默发码」准备该平台" };
  }

  const tabId = row.tabId;
  const sel = recipe.selectors || {};
  if (autoAgree) await runInTabFrames(tabId, pageTickAgreement, []);
  const rFill = await runInTabFrames(tabId, pageFillInput, ["code", cleanCode, sel.codeInput || []]);
  if (!rFill.some((x) => x && x.ok)) {
    return { ok: false, error: "未在后台页找到验证码输入框，可点「看这页」查看" };
  }
  await sleep(260);
  const rSub = await runInTabFrames(tabId, pageClickText, [sel.submitBtnText || ["登录", "立即登录", "注册 / 登录", "登录/注册", "Continue", "Sign in", "Verify"]]);
  if (!rSub.some((x) => x && x.ok)) {
    // Fallback: press Enter inside active form
    await runInTabFrames(tabId, () => {
      const form = document.activeElement?.closest?.("form");
      if (form) form.requestSubmit ? form.requestSubmit() : form.submit();
    }, []);
  }

  row.statusHint = "已提交验证码，正在校验登录并自动领 Key…";
  await sleep(2400);

  const info = await inspectTab(tabId, recipe);
  let gatewayData = null;
  if (info?.stage === "captcha_required") {
    row.stage = "captcha_required";
    row.captchaDetected = true;
    row.captchaReason = info.merged.captchaReason || "安全滑块验证";
    row.statusHint = `${row.captchaReason}，点「去过验证」手动完成后自动入池`;
  } else if (info?.stage === "logged_in") {
    const claimed = await claimKeyFromTab(tabId, recipe, row, true);
    if (claimed.gatewayData) gatewayData = claimed.gatewayData;
  } else {
    row.statusHint = "验证码已提交；若仍未跳转可点「看这页」核对提示";
  }

  await saveRowMap(map);
  return { ok: true, row: sanitizeRow(providerId, recipe, row), gatewayData };
}

async function handleRowSwitchQr({ providerId }) {
  const recipe = await getRecipe(providerId);
  if (!recipe) return { ok: false, error: "不支持该平台" };
  const map = await loadRowMap();
  if (!map[providerId]?.tabId || !(await tabStillAlive(map[providerId].tabId))) {
    await handleMultiPrepare({ providerIds: [providerId], phone: "", autoSendCode: false, keepExisting: true });
  }
  const freshMap = await loadRowMap();
  const row = freshMap[providerId];
  if (!row?.tabId) return { ok: false, error: "打开登录页失败" };

  const sel = recipe.selectors || {};
  const r = await runInTabFrames(row.tabId, pageClickText, [sel.qrSwitchText || ["扫码登录", "微信登录", "支付宝", "二维码"]]);
  const hit = (r.find((x) => x && x.ok) || {}).clickedText || "";
  // Activate tab in the main pane RIGHT NEXT TO the pinned Side Panel so user scans native crisp QR!
  try { await chrome.tabs.update(row.tabId, { active: true }); } catch {}
  row.statusHint = hit
    ? `已在左侧主窗口切到「${hit}」，扫完后自动领 Key 并关闭`
    : "已在左侧主窗口显示登录页，扫码完成后自动领 Key 入池";
  await saveRowMap(freshMap);
  return { ok: true, row: sanitizeRow(providerId, recipe, row) };
}

async function handleRowClaim({ providerId }) {
  const recipe = await getRecipe(providerId);
  if (!recipe) return { ok: false, error: "不支持该平台" };
  const map = await loadRowMap();
  const row = map[providerId];
  if (!row?.tabId || !(await tabStillAlive(row.tabId))) {
    return { ok: false, error: "该平台当前没有活跃标签页" };
  }
  const claimed = await claimKeyFromTab(row.tabId, recipe, row, true);
  await saveRowMap(map);
  return { ok: true, row: sanitizeRow(providerId, recipe, row), gatewayData: claimed.gatewayData || null };
}

async function handleRowFocus({ providerId }) {
  const recipe = await getRecipe(providerId);
  if (!recipe) return { ok: false, error: "不支持该平台" };
  const map = await loadRowMap();
  let row = map[providerId];
  if (!row?.tabId || !(await tabStillAlive(row.tabId))) {
    const { tabId, owned } = await openOrReuseProviderTab(recipe, row);
    row = {
      providerId,
      providerName: recipe.name,
      tabId,
      owned,
      stage: "need_login",
      statusHint: "已在左侧显示官网页面，登录后自动领 Key 入池",
    };
    map[providerId] = row;
    await saveRowMap(map);
  }
  await chrome.tabs.update(row.tabId, { active: true });
  return { ok: true, row: sanitizeRow(providerId, recipe, row) };
}

async function handleMultiPoll() {
  const recipes = await getRecipes();
  const byId = Object.fromEntries(recipes.map((r) => [r.providerId, r]));
  const map = await loadRowMap();
  let changed = false;
  let gatewayData = null;

  for (const [pid, row] of Object.entries(map)) {
    const recipe = byId[pid];
    if (!recipe || !row || !row.tabId || row.stage === "authorized") continue;
    const info = await inspectTab(row.tabId, recipe);
    if (!info) {
      row.tabId = null;
      row.stage = "idle";
      changed = true;
      continue;
    }
    row.hasQrCode = info.merged.hasQrCode;
    if (info.stage === "logged_in") {
      const claimed = await claimKeyFromTab(row.tabId, recipe, row, true);
      if (claimed.gatewayData) gatewayData = claimed.gatewayData;
      changed = true;
    } else if (info.stage === "captcha_required" && !row.captchaDetected) {
      row.stage = "captcha_required";
      row.captchaDetected = true;
      row.captchaReason = info.merged.captchaReason || "安全验证";
      row.statusHint = `${row.captchaReason}，点「去过验证」在左侧完成`;
      changed = true;
    } else if (info.stage !== "captcha_required" && row.captchaDetected) {
      row.captchaDetected = false;
      row.stage = "need_login";
      row.statusHint = "安全验证已清除，继续输入验证码或等待跳转…";
      changed = true;
    }
  }

  if (changed) await saveRowMap(map);
  const rows = Object.entries(map).map(([pid, row]) => sanitizeRow(pid, byId[pid], row));
  return { ok: true, rows, gatewayData };
}

async function handleMultiClose({ providerId = "" } = {}) {
  const map = await loadRowMap();
  const targets = providerId ? [providerId] : Object.keys(map);
  for (const pid of targets) {
    const row = map[pid];
    if (row?.owned && row?.tabId) {
      try { await chrome.tabs.remove(row.tabId); } catch {}
    }
    delete map[pid];
  }
  await saveRowMap(map);
  return { ok: true, rows: [] };
}

async function handleAutoHarvestLoggedIn({ scheduled = false } = {}) {
  // 1. Trigger local backend zero-touch sync (auto-import local keys + auto-heal deprecated models + refresh)
  let syncRes = null;
  let livePids = new Set();
  try {
    syncRes = await apiFetch("/api/auto/sync", "POST", { includeHealthy: !scheduled, scheduled: Boolean(scheduled) });
    for (const a of (syncRes.accounts || [])) {
      const bal = a.balanceInfo || {};
      if (a.enabled && (a.effectiveStatus === "healthy" || bal.isFreeAvailable)) {
        livePids.add(a.providerId);
      }
    }
  } catch {}

  // 2. Silently check unconnected free-tier providers in background tabs (active: false).
  //    If already logged in -> harvest API key automatically and close tab.
  //    If NOT logged in or CAPTCHA shown -> close tab immediately without bothering user or bypassing anything!
  const recipes = await getRecipes(true);
  const skipPaidOnly = new Set(["deepseek", "moonshot"]);
  const harvested = [];
  const skippedNeedLogin = [];

  for (const recipe of recipes) {
    const pid = recipe.providerId;
    if (livePids.has(pid) || skipPaidOnly.has(pid)) continue;
    let tabId = null;
    let owned = false;
    try {
      const opened = await openOrReuseProviderTab(recipe, null);
      tabId = opened.tabId;
      owned = opened.owned;
      const info = await inspectTab(tabId, recipe);
      if (info?.stage === "logged_in") {
        const tmpRow = { providerId: pid, providerName: recipe.name, tabId, owned, stage: "logged_in" };
        const claimed = await claimKeyFromTab(tabId, recipe, tmpRow, true);
        if (claimed.ok && tmpRow.stage === "authorized") {
          harvested.push({ providerId: pid, providerName: recipe.name, headline: tmpRow.authorizedResult?.balanceHeadline || "已入池" });
          if (claimed.gatewayData) syncRes = claimed.gatewayData;
        }
      } else {
        skippedNeedLogin.push(recipe.name);
      }
    } catch {} finally {
      if (owned && tabId) {
        try { await chrome.tabs.remove(tabId); } catch {}
      }
    }
  }

  const meta = {
    lastRunAt: new Date().toISOString(),
    scheduled: Boolean(scheduled),
    harvestedCount: harvested.length,
    importedCount: syncRes?.importedCount || 0,
    healedCount: (syncRes?.healedModels || []).length,
  };
  try {
    await chrome.storage.local.set({ [HARVEST_META_KEY]: meta });
  } catch {}

  return {
    ok: true,
    scheduled: Boolean(scheduled),
    harvested,
    skippedNeedLogin,
    importedCount: syncRes?.importedCount || 0,
    healedModels: syncRes?.healedModels || [],
    meta,
    gatewayData: syncRes,
  };
}

// ── Message Router ──────────────────────────────────────────────────────────
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  const type = msg?.type || "";
  (async () => {
    try {
      if (type === "GET_RECIPES") {
        return { ok: true, providers: await getRecipes(Boolean(msg.force)) };
      }
      if (type === "MULTI_STATE") {
        const recipes = await getRecipes();
        const byId = Object.fromEntries(recipes.map((r) => [r.providerId, r]));
        const map = await loadRowMap();
        return {
          ok: true,
          rows: Object.entries(map).map(([pid, row]) => sanitizeRow(pid, byId[pid], row)),
        };
      }
      if (type === "MULTI_PREPARE") return await handleMultiPrepare(msg);
      if (type === "ROW_SEND_CODE") return await handleRowSendCode(msg);
      if (type === "ROW_SUBMIT_CODE") return await handleRowSubmitCode(msg);
      if (type === "ROW_SWITCH_QR") return await handleRowSwitchQr(msg);
      if (type === "ROW_CLAIM") return await handleRowClaim(msg);
      if (type === "ROW_FOCUS") return await handleRowFocus(msg);
      if (type === "MULTI_POLL") return await handleMultiPoll();
      if (type === "MULTI_CLOSE") return await handleMultiClose(msg);
      if (type === "AUTO_HARVEST_LOGGED_IN") return await handleAutoHarvestLoggedIn({ scheduled: false });
      if (type === "GET_HARVEST_CONFIG") {
        const data = await getHarvestConfig();
        return { ok: true, ...data };
      }
      if (type === "SET_HARVEST_CONFIG") {
        const cur = (await getHarvestConfig()).config;
        const next = {
          enabled: msg.enabled !== undefined ? Boolean(msg.enabled) : cur.enabled,
          periodMinutes: msg.periodMinutes !== undefined ? Math.max(60, Math.min(1440, Number(msg.periodMinutes) || 360)) : cur.periodMinutes,
        };
        await chrome.storage.local.set({ [HARVEST_CFG_KEY]: next });
        await syncHarvestAlarm();
        return { ok: true, config: next };
      }
      return { ok: false, error: `Unknown message type: ${type}` };
    } catch (err) {
      return { ok: false, error: String(err?.message || err) };
    }
  })().then(sendResponse);
  return true; // keep async message channel open
});

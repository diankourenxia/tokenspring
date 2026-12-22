/* TokenSpring Chrome Side Panel UI Controller (MV3, zero inline scripts) */

const API_BASE = "http://127.0.0.1:8789";
const ORDER = [
  "tencent-tokenhub", "siliconflow", "modelscope", "dashscope", "volcengine-ark", "deepseek", "moonshot", "zhipu",
  "nvidia-nim", "groq", "openrouter", "gemini", "mistral", "cerebras",
];

const state = {
  tab: "claim",
  billFilter: "cn",
  gatewayOk: false,
  boot: null,
  recipes: [],
  picked: new Set(),
  didInitPick: false,
  rows: {},
  drafts: {},
  busyAll: false,
  busyRows: new Set(),
  polling: false,
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));

let _toastTimer = null;
function toast(msg, isErr = false) {
  const el = $("spToast");
  el.textContent = msg;
  el.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove("show"), 3000);
}

async function api(path, method = "GET", body = null) {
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

function sendBg(msg) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(msg, (res) => {
      if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
      resolve(res || {});
    });
  });
}

function isAccountLive(a) {
  const bal = a.balanceInfo || {};
  if (!a.enabled) return false;
  if (bal.checked) return Boolean(bal.isFreeAvailable);
  return a.effectiveStatus === "healthy" || a.effectiveStatus === "untested";
}

function getConnectedPids() {
  return new Set(((state.boot?.accounts) || []).filter(isAccountLive).map((a) => a.providerId));
}

function getOrderedRecipes() {
  const list = (state.recipes || []).slice();
  list.sort((a, b) => {
    const ia = ORDER.indexOf(a.providerId);
    const ib = ORDER.indexOf(b.providerId);
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
  });
  return list;
}

function ensureDefaultPick() {
  if (state.didInitPick || state.picked.size > 0) return;
  const connected = getConnectedPids();
  const list = getOrderedRecipes();
  const cnUnclaimed = list.filter((p) => p.cnDirect && !connected.has(p.providerId));
  const picks = cnUnclaimed.length ? cnUnclaimed : list.filter((p) => !connected.has(p.providerId)).slice(0, 4);
  picks.forEach((p) => state.picked.add(p.providerId));
  state.didInitPick = true;
}

async function loadAll(quiet = true) {
  try {
    const [boot, recRes, stRes] = await Promise.all([
      api("/api/bootstrap"),
      sendBg({ type: "GET_RECIPES" }),
      sendBg({ type: "MULTI_STATE" }),
    ]);
    state.gatewayOk = true;
    state.boot = boot;
    if (Array.isArray(recRes.providers)) state.recipes = recRes.providers;
    if (Array.isArray(stRes.rows)) {
      state.rows = {};
      stRes.rows.forEach((r) => { if (r?.providerId) state.rows[r.providerId] = r; });
    }
    $("spOfflineBanner").style.display = "none";
    renderAll();
    if (!quiet) toast("已同步最新余额与状态");
  } catch (err) {
    state.gatewayOk = false;
    $("spOfflineBanner").style.display = "flex";
    $("spLivePill").textContent = "本地网关未连接";
    try {
      const recRes = await sendBg({ type: "GET_RECIPES" });
      if (Array.isArray(recRes.providers)) state.recipes = recRes.providers;
      renderClaimPane();
    } catch {}
    if (!quiet) toast("连接本地网关失败：" + err.message, true);
  }
}

function renderAll() {
  const accs = state.boot?.accounts || [];
  const live = accs.filter(isAccountLive);
  const freeCap = live.reduce((s, a) => s + Number(a.remainingToday || 0), 0);

  $("spLivePill").textContent = state.gatewayOk
    ? `${live.length} 家已通 · 剩 ${freeCap.toLocaleString("en-US")} 次`
    : "本地网关未连接";
  $("tabPoolCnt").textContent = String(live.length);
  $("kpiLive").textContent = `${live.length} 家`;
  $("kpiCap").textContent = `${freeCap.toLocaleString("en-US")} 次`;

  renderClaimPane();
  renderBillingPane();
  renderPoolPane(live);
}

function renderBillingPane() {
  const billing = state.boot?.billing;
  const listEl = $("spBillingList");
  if (!listEl) return;
  if (!billing) {
    listEl.innerHTML = `<div class="empty-box">正在同步各平台充值与付费余额信息…</div>`;
    return;
  }

  const b = billing.budget || {};
  $("spPaidFallbackChk").checked = Boolean(b.paidFallbackEnabled);
  $("spBudgetHint").textContent = `auto:free 始终 0 元 · 今日兜底已估 ¥${Number(b.spentCnyToday || 0).toFixed(3)} / ¥${b.dailyBudgetCny || 5}（${b.paidCallsToday || 0} 次）`;
  document.querySelectorAll("[data-sp-cap]").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.spCap) === Number(b.dailyBudgetCny || 5));
  });

  const items = (billing.providers || []).filter((p) => {
    if (state.billFilter === "cn") return p.cnPay;
    if (state.billFilter === "global") return !p.cnPay;
    return true;
  });

  listEl.innerHTML = items.map((p) => {
    const shortName = p.name.split(" ")[0];
    const balTxt = p.hasPaidBalance
      ? `${p.paidCurrency === "USD" ? "$" : "¥"}${Number(p.paidBalance).toFixed(2)}`
      : (p.connected ? "已接入" : "未接入");
    const balCls = p.hasPaidBalance ? "badge-good" : (p.connected ? "badge-soft" : "badge-warn");
    return `
      <div class="v-row ${p.hasPaidBalance ? "is-done" : ""}">
        <div class="v-top">
          <span class="v-name">${esc(shortName)} <span style="font-size:11px;font-weight:500;color:var(--ink-3);">${esc(p.minTopup || "")}</span></span>
          <span class="badge ${balCls} num">${esc(balTxt)}</span>
        </div>
        <div class="pay-tags">
          ${(p.methods || []).map((m) => `<span class="pay-tag ${/微信|支付宝/.test(m) ? "cn" : ""}">${esc(m)}</span>`).join("")}
        </div>
        <div class="v-hint">${esc(p.priceNote || "")}</div>
        <div class="v-sub-actions" style="justify-content:space-between;">
          <div style="display:flex;gap:5px;align-items:center;">
            ${p.rechargeUrl ? `<button type="button" class="btn btn-xs btn-cta" data-open-pay="${esc(p.rechargeUrl)}">左侧去充值 ↗</button>` : ""}
            ${p.connected
              ? `<button type="button" class="btn btn-xs" data-sp-check="${esc(p.accountId)}">刷余额</button>`
              : `<button type="button" class="btn btn-xs btn-brand-soft" data-sp-goclaim="${esc(p.providerId)}">领 Key</button>`}
          </div>
          ${p.connected && p.supportsPaidFallback ? `
            <label class="chk" style="font-size:11px;">
              <input type="checkbox" data-sp-allow="${esc(p.accountId)}" ${p.paidFallbackAllowed ? "checked" : ""} />
              <span>兜底</span>
            </label>
          ` : ""}
        </div>
      </div>
    `;
  }).join("");

  listEl.querySelectorAll("[data-open-pay]").forEach((btn) => {
    btn.addEventListener("click", () => {
      // Open official checkout page in the main Chrome pane right next to the pinned Side Panel!
      chrome.tabs.create({ url: btn.dataset.openPay, active: true });
      toast("已在左侧打开官方充值页，扫码付完点「刷余额」即可");
    });
  });
  listEl.querySelectorAll("[data-sp-check]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const aid = btn.dataset.spCheck;
      btn.disabled = true;
      btn.textContent = "查中…";
      try {
        const d = await api("/api/balance/check", "POST", { id: aid, probeChat: false });
        if (state.boot) {
          if (d.accounts) state.boot.accounts = d.accounts;
          if (d.billing) state.boot.billing = d.billing;
          if (d.agentManifest) state.boot.agentManifest = d.agentManifest;
        }
        renderAll();
        toast(`真实余额：${(d.balanceInfo || {}).headline || "已刷新"}`);
      } catch (err) { toast(err.message, true); }
      finally { btn.disabled = false; btn.textContent = "刷余额"; }
    });
  });
  listEl.querySelectorAll("[data-sp-goclaim]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.picked.add(btn.dataset.spGoclaim);
      state.didInitPick = true;
      switchSideTab("claim");
      renderClaimPane();
    });
  });
  listEl.querySelectorAll("[data-sp-allow]").forEach((cb) => {
    cb.addEventListener("change", () => saveSpBudget({ accountId: cb.dataset.spAllow, paidFallbackAllowed: cb.checked }));
  });
}

async function saveSpBudget(patch) {
  try {
    const res = await api("/api/billing/budget", "POST", patch);
    if (state.boot) {
      if (res.billing) state.boot.billing = res.billing;
      if (res.accounts) state.boot.accounts = res.accounts;
      if (res.agentManifest) state.boot.agentManifest = res.agentManifest;
    }
    renderAll();
    const b = res.billing?.budget || {};
    toast(b.paidFallbackEnabled ? `已开启兜底（每日上限 ¥${b.dailyBudgetCny}）` : `已切回纯免费保护（上限 ¥${b.dailyBudgetCny}）`);
  } catch (err) {
    toast(err.message, true);
  }
}

function switchSideTab(tabName) {
  state.tab = tabName;
  document.querySelectorAll(".sp-tab[data-tab]").forEach((x) => {
    const on = x.dataset.tab === state.tab;
    x.classList.toggle("active", on);
    x.setAttribute("aria-selected", on ? "true" : "false");
  });
  $("pane-claim").classList.toggle("active", state.tab === "claim");
  $("pane-billing").classList.toggle("active", state.tab === "billing");
  $("pane-pool").classList.toggle("active", state.tab === "pool");
}

function buildRowVm(pid, meta, connected) {
  const raw = state.rows[pid] || {};
  const isLive = connected.has(pid) || raw.stage === "authorized";
  const stage = isLive ? "authorized" : (raw.stage || "idle");
  const busy = state.busyRows.has(pid);

  let cls = "";
  let badgeCls = "badge-soft";
  let badgeTxt = "待发码";
  let hint = raw.statusHint || (meta.preferredMode === "qr"
    ? "点上方发码或点下方「扫码」在左侧直接扫"
    : "点上方后台静默发码，收到短信填这里回车");

  if (busy) {
    badgeCls = "badge-warn";
    badgeTxt = "处理中…";
  } else if (stage === "authorized") {
    cls = "is-done";
    badgeCls = "badge-good";
    badgeTxt = "✓ 已入池";
    hint = raw.statusHint || (raw.authorizedResult?.balanceHeadline ? `余额：${raw.authorizedResult.balanceHeadline}` : "已自动加入 auto:free");
  } else if (stage === "captcha_required" || raw.captchaDetected) {
    cls = "is-captcha";
    badgeCls = "badge-warn";
    badgeTxt = "⚠️ 需过验证";
    hint = raw.captchaReason ? `${raw.captchaReason}，点「去过验证」在左侧划过` : "需手动过安全验证，点「去过验证」";
  } else if (stage === "logged_in") {
    cls = "is-sent";
    badgeCls = "badge-good";
    badgeTxt = "已登录";
  } else if (stage === "error") {
    cls = "is-error";
    badgeCls = "badge-err";
    badgeTxt = "需重试";
  } else if (raw.smsSent) {
    cls = "is-sent";
    badgeCls = "badge-good";
    badgeTxt = "已发短信";
  } else if (raw.phonePrefilled) {
    cls = "is-sent";
    badgeCls = "badge-soft";
    badgeTxt = "已填手机";
  } else if (raw.hasTab) {
    cls = "is-sent";
    badgeCls = "badge-soft";
    badgeTxt = "后台就绪";
  }

  return { raw, stage, busy, cls, badgeCls, badgeTxt, hint };
}

function renderClaimPane() {
  ensureDefaultPick();
  const connected = getConnectedPids();
  const list = getOrderedRecipes();
  const byId = Object.fromEntries(list.map((r) => [r.providerId, r]));

  // Clean connected providers out of picked set
  for (const pid of Array.from(state.picked)) {
    if (connected.has(pid) || !byId[pid]) state.picked.delete(pid);
  }

  // Pills
  const pillsEl = $("spProviderPills");
  pillsEl.innerHTML = list.map((p) => {
    const isLive = connected.has(p.providerId) || state.rows[p.providerId]?.stage === "authorized";
    const checked = state.picked.has(p.providerId);
    const cls = isLive ? "done" : (checked ? "checked" : "");
    const mark = isLive ? "●" : (checked ? "✓" : "+");
    const shortName = p.name.split(" ")[0];
    return `<button type="button" class="pill ${cls}" data-pill="${esc(p.providerId)}">${mark} ${esc(shortName)}${isLive ? " 已通" : ""}</button>`;
  }).join("");
  pillsEl.querySelectorAll("[data-pill]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pid = btn.dataset.pill;
      state.didInitPick = true;
      if (state.picked.has(pid)) state.picked.delete(pid);
      else state.picked.add(pid);
      renderClaimPane();
    });
  });

  // Update CTA & close button
  const pickedIds = Array.from(state.picked).filter((pid) => byId[pid]);
  const activeTabIds = Object.keys(state.rows).filter((pid) => state.rows[pid]?.hasTab);
  $("btnCloseBgTabs").style.display = activeTabIds.length > 0 ? "inline" : "none";

  const prepBtn = $("btnMultiPrepare");
  prepBtn.disabled = state.busyAll || pickedIds.length === 0;
  const autoSend = $("spAutoSend").checked;
  prepBtn.textContent = state.busyAll
    ? "后台静默打开并填号中…"
    : (pickedIds.length
        ? (autoSend ? `⚡ 后台静默发码（${pickedIds.length} 家）` : `⚡ 后台静默填号（${pickedIds.length} 家）`)
        : "请先点下方平台标签勾选");

  // Rows list (picked + any active background tabs)
  const rowIds = [];
  const seen = new Set();
  pickedIds.forEach((pid) => { if (!seen.has(pid)) { seen.add(pid); rowIds.push(pid); } });
  Object.keys(state.rows).forEach((pid) => {
    if (byId[pid] && !seen.has(pid) && state.rows[pid]?.stage && state.rows[pid].stage !== "idle") {
      seen.add(pid);
      rowIds.push(pid);
    }
  });

  const rowsEl = $("spRowsList");
  if (!rowIds.length) {
    rowsEl.innerHTML = `<div class="empty-box">点击上方平台标签勾选，下面即刻出现各自的验证码输入框。</div>`;
    return;
  }

  // Protect focused SMS input while background poller runs!
  const activeEl = document.activeElement;
  const focusedPid = activeEl?.dataset?.code || "";
  const selStart = focusedPid ? activeEl.selectionStart : null;
  const selEnd = focusedPid ? activeEl.selectionEnd : null;
  const curIds = Array.from(rowsEl.querySelectorAll("[data-row]")).map((el) => el.dataset.row);
  const sameOrder = curIds.length === rowIds.length && curIds.every((id, i) => id === rowIds[i]);

  if (sameOrder && focusedPid) {
    let needFullRebuild = false;
    rowIds.forEach((pid) => {
      const el = rowsEl.querySelector(`[data-row="${CSS.escape(pid)}"]`);
      if (!el) return;
      const vm = buildRowVm(pid, byId[pid], connected);
      if (vm.stage === "authorized" && !el.classList.contains("is-done")) {
        needFullRebuild = true;
        return;
      }
      el.className = `v-row ${vm.cls}`;
      const b = el.querySelector("[data-rbadge]");
      if (b) { b.className = `badge ${vm.badgeCls}`; b.textContent = vm.badgeTxt; }
      const h = el.querySelector("[data-rhint]");
      if (h && h.textContent !== vm.hint) h.textContent = vm.hint;
    });
    if (!needFullRebuild) return;
  }

  rowsEl.innerHTML = rowIds.map((pid) => {
    const meta = byId[pid];
    const vm = buildRowVm(pid, meta, connected);
    const shortName = meta.name.split(" ")[0];
    const draft = state.drafts[pid] || "";
    const isCaptcha = vm.stage === "captcha_required" || vm.raw.captchaDetected;
    const isLogged = vm.stage === "logged_in";

    let bodyHtml = "";
    if (vm.stage === "authorized") {
      bodyHtml = "";
    } else if (isLogged) {
      bodyHtml = `
        <div class="v-sub-actions">
          <button type="button" class="btn btn-xs btn-cta" data-claim="${esc(pid)}" ${vm.busy ? "disabled" : ""}>⚡ 立即领 Key</button>
          <button type="button" class="btn btn-xs" data-focus="${esc(pid)}">看这页</button>
        </div>
      `;
    } else {
      bodyHtml = `
        <div class="v-input-row">
          <input class="code-inp" data-code="${esc(pid)}" type="text" inputmode="numeric" autocomplete="one-time-code" value="${esc(draft)}" placeholder="填短信验证码" ${vm.busy ? "disabled" : ""} />
          <button type="button" class="btn btn-sm btn-cta" data-submit="${esc(pid)}" ${vm.busy ? "disabled" : ""}>${vm.busy ? "处理中" : "确认领 Key"}</button>
        </div>
        <div class="v-sub-actions">
          <button type="button" class="btn btn-xs" data-send="${esc(pid)}" ${vm.busy ? "disabled" : ""}>${vm.raw.smsSent ? "重发" : "发码"}</button>
          ${(meta.supportedModes || []).includes("qr") ? `<button type="button" class="btn btn-xs" data-qr="${esc(pid)}" ${vm.busy ? "disabled" : ""}>扫码</button>` : ""}
          <button type="button" class="btn btn-xs ${isCaptcha ? "btn-cta" : ""}" data-focus="${esc(pid)}">${isCaptcha ? "去过验证 ↗" : "看这页"}</button>
        </div>
      `;
    }

    return `
      <div class="v-row ${vm.cls}" data-row="${esc(pid)}">
        <div class="v-top">
          <span class="v-name">${esc(shortName)}</span>
          <span class="badge ${vm.badgeCls}" data-rbadge>${esc(vm.badgeTxt)}</span>
        </div>
        <div class="v-hint" data-rhint>${esc(vm.hint)}</div>
        ${bodyHtml}
      </div>
    `;
  }).join("");

  rowsEl.querySelectorAll("[data-code]").forEach((inp) => {
    const pid = inp.dataset.code;
    inp.addEventListener("input", () => { state.drafts[pid] = inp.value; });
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitRowCode(pid);
      }
    });
  });
  rowsEl.querySelectorAll("[data-submit]").forEach((b) => b.addEventListener("click", () => submitRowCode(b.dataset.submit)));
  rowsEl.querySelectorAll("[data-send]").forEach((b) => b.addEventListener("click", () => sendRowCode(b.dataset.send)));
  rowsEl.querySelectorAll("[data-qr]").forEach((b) => b.addEventListener("click", () => switchRowQr(b.dataset.qr)));
  rowsEl.querySelectorAll("[data-claim]").forEach((b) => b.addEventListener("click", () => claimRowKey(b.dataset.claim)));
  rowsEl.querySelectorAll("[data-focus]").forEach((b) => b.addEventListener("click", () => focusRowTab(b.dataset.focus)));

  if (focusedPid) {
    const inp = rowsEl.querySelector(`[data-code="${CSS.escape(focusedPid)}"]`);
    if (inp) {
      inp.focus();
      if (typeof selStart === "number" && typeof selEnd === "number") {
        try { inp.setSelectionRange(selStart, selEnd); } catch {}
      }
    }
  }
}

function renderPoolPane(live) {
  const el = $("spAccountsList");
  if (!live.length) {
    el.innerHTML = `<div class="empty-box">还没有已连通的免费通道，切回「⚡ 一键领 Key」或直接粘 Key 即可。</div>`;
    return;
  }
  el.innerHTML = live.map((a) => {
    const bal = a.balanceInfo || {};
    const hl = bal.headline || `今日约剩 ${a.remainingToday} / ${a.dailyLimit} 次`;
    const pct = Math.max(4, typeof a.remainingPct === "number" ? a.remainingPct : 100);
    return `
      <div class="acc-card">
        <div class="acc-head">
          <span class="acc-name">${esc(a.providerName)}</span>
          <span class="badge badge-good num">${a.lastLatencyMs ? `${a.lastLatencyMs}ms` : "可用"}</span>
        </div>
        <div class="acc-bal">${esc(hl)}</div>
        <div class="acc-sub mono">${esc(a.defaultModel || "")} · ${esc(a.maskedKey || "")}</div>
        <div class="bar"><i style="width:${pct}%"></i></div>
      </div>
    `;
  }).join("");
}

function applyBgRows(res) {
  if (Array.isArray(res.rows)) {
    res.rows.forEach((r) => { if (r?.providerId) state.rows[r.providerId] = r; });
  }
  if (res.row?.providerId) {
    state.rows[res.row.providerId] = res.row;
  }
  if (res.gatewayData?.accounts && state.boot) {
    state.boot.accounts = res.gatewayData.accounts;
    state.boot.summary = res.gatewayData.summary;
    state.boot.agentManifest = res.gatewayData.agentManifest;
    renderAll();
  } else {
    renderClaimPane();
  }
}

async function prepareAll() {
  const ids = Array.from(state.picked);
  if (!ids.length) return toast("请先勾选至少一家平台", true);
  if (state.busyAll) return;

  const phone = $("spPhoneInput").value.trim();
  const autoSendCode = $("spAutoSend").checked && Boolean(phone);
  const autoAgree = $("spAutoAgree").checked;

  state.busyAll = true;
  renderClaimPane();
  toast(`正在后台静默准备 ${ids.length} 家（当前页面不会跳转）…`);
  try {
    const res = await sendBg({
      type: "MULTI_PREPARE",
      providerIds: ids,
      phone,
      autoSendCode,
      autoAgree,
    });
    if (!res.ok) throw new Error(res.error || "准备失败");
    applyBgRows(res);
    const doneN = (res.rows || []).filter((r) => r.stage === "authorized").length;
    const sentN = (res.rows || []).filter((r) => r.smsSent).length;
    if (doneN === ids.length) toast(`✓ 所选 ${doneN} 家全部已自动领 Key 入池！`);
    else if (sentN > 0) toast(`已后台向 ${sentN} 家发码，收到短信直接填对应行`);
    else toast(`后台已就绪 ${ids.length} 家，可直接填码或点「扫码」`);
  } catch (err) {
    toast(err.message, true);
  } finally {
    state.busyAll = false;
    renderClaimPane();
  }
}

async function sendRowCode(pid) {
  if (state.busyRows.has(pid) || state.busyAll) return;
  const phone = $("spPhoneInput").value.trim();
  if (!phone) {
    $("spPhoneInput").focus();
    return toast("请先在最上方输入一次手机号", true);
  }
  state.busyRows.add(pid);
  renderClaimPane();
  try {
    const res = await sendBg({
      type: "ROW_SEND_CODE",
      providerId: pid,
      phone,
      autoAgree: $("spAutoAgree").checked,
    });
    if (!res.ok) throw new Error(res.error || "发码失败");
    applyBgRows(res);
    toast(res.row?.statusHint || "已触发发码");
  } catch (err) {
    toast(err.message, true);
  } finally {
    state.busyRows.delete(pid);
    renderClaimPane();
  }
}

async function submitRowCode(pid) {
  if (state.busyRows.has(pid) || state.busyAll) return;
  const inp = $("spRowsList").querySelector(`[data-code="${CSS.escape(pid)}"]`);
  const code = (inp ? inp.value : (state.drafts[pid] || "")).trim();
  if (!code) {
    inp?.focus();
    return toast("请先输入收到的验证码", true);
  }
  state.drafts[pid] = code;
  state.busyRows.add(pid);
  renderClaimPane();
  try {
    const res = await sendBg({
      type: "ROW_SUBMIT_CODE",
      providerId: pid,
      code,
      autoAgree: $("spAutoAgree").checked,
    });
    if (!res.ok) throw new Error(res.error || "提交失败");
    if (res.row?.stage === "authorized") {
      delete state.drafts[pid];
      toast(`✓ ${res.row.providerName} 已自动领 Key 入池！`);
    } else {
      toast(res.row?.statusHint || "验证码已提交");
    }
    applyBgRows(res);
  } catch (err) {
    toast(err.message, true);
  } finally {
    state.busyRows.delete(pid);
    renderClaimPane();
  }
}

async function switchRowQr(pid) {
  if (state.busyRows.has(pid) || state.busyAll) return;
  state.busyRows.add(pid);
  renderClaimPane();
  try {
    const res = await sendBg({ type: "ROW_SWITCH_QR", providerId: pid });
    if (!res.ok) throw new Error(res.error || "切扫码失败");
    applyBgRows(res);
    toast("已在左侧展示扫码页，扫完自动领 Key 入池");
  } catch (err) {
    toast(err.message, true);
  } finally {
    state.busyRows.delete(pid);
    renderClaimPane();
  }
}

async function claimRowKey(pid) {
  if (state.busyRows.has(pid) || state.busyAll) return;
  state.busyRows.add(pid);
  renderClaimPane();
  try {
    const res = await sendBg({ type: "ROW_CLAIM", providerId: pid });
    if (!res.ok) throw new Error(res.error || "领 Key 失败");
    applyBgRows(res);
    toast(res.row?.stage === "authorized" ? `✓ ${res.row.providerName} 已自动入池！` : (res.row?.statusHint || "未读到明文 Key"));
  } catch (err) {
    toast(err.message, true);
  } finally {
    state.busyRows.delete(pid);
    renderClaimPane();
  }
}

async function focusRowTab(pid) {
  try {
    const res = await sendBg({ type: "ROW_FOCUS", providerId: pid });
    if (!res.ok) throw new Error(res.error || "切换失败");
    applyBgRows(res);
  } catch (err) {
    toast(err.message, true);
  }
}

async function pollActiveRows() {
  if (state.polling || state.busyAll) return;
  const hasActive = Object.values(state.rows).some((r) => r && r.hasTab && r.stage !== "authorized");
  if (!hasActive) return;
  state.polling = true;
  try {
    const prevDone = new Set(Object.values(state.rows).filter((r) => r.stage === "authorized").map((r) => r.providerId));
    const res = await sendBg({ type: "MULTI_POLL" });
    if (res.ok) {
      applyBgRows(res);
      (res.rows || []).forEach((r) => {
        if (r.stage === "authorized" && !prevDone.has(r.providerId)) {
          delete state.drafts[r.providerId];
          toast(`✓ ${r.providerName} 已自动领 Key 入池！`);
        }
      });
    }
  } catch {}
  finally { state.polling = false; }
}

async function init() {
  // Restore theme, RAM-only session phone & scheduled harvest config
  try {
    const local = await chrome.storage.local.get("ts_theme");
    if (local.ts_theme === "dark") document.documentElement.setAttribute("data-theme", "dark");
    const sess = await chrome.storage.session.get("ts_phone");
    if (sess.ts_phone) $("spPhoneInput").value = sess.ts_phone;
    const hcfg = await sendBg({ type: "GET_HARVEST_CONFIG" });
    if (hcfg?.ok) {
      if ($("spScheduledHarvest")) $("spScheduledHarvest").checked = Boolean(hcfg.config?.enabled);
      if ($("spHarvestMeta")) {
        const m = hcfg.meta;
        if (m?.lastRunAt) {
          const hhmm = new Date(m.lastRunAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
          $("spHarvestMeta").textContent = `上次 ${hhmm}`;
        } else {
          $("spHarvestMeta").textContent = hcfg.config?.enabled ? "已开启" : "已关闭";
        }
      }
    }
  } catch {}

  if ($("spScheduledHarvest")) {
    $("spScheduledHarvest").addEventListener("change", async () => {
      const enabled = $("spScheduledHarvest").checked;
      try {
        await sendBg({ type: "SET_HARVEST_CONFIG", enabled });
        if ($("spHarvestMeta")) $("spHarvestMeta").textContent = enabled ? "已开启" : "已关闭";
        toast(enabled ? "已开启每 6 小时静默巡检（仅收割已登录平台）" : "已关闭定时静默巡检");
      } catch (err) {
        toast(err.message || "保存失败", true);
      }
    });
  }

  $("spPhoneInput").addEventListener("input", () => {
    const v = $("spPhoneInput").value.trim();
    chrome.storage.session.set({ ts_phone: v }).catch(() => {});
  });
  $("spPhoneInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); prepareAll(); }
  });
  $("spAutoSend").addEventListener("change", () => renderClaimPane());
  $("btnMultiPrepare").addEventListener("click", prepareAll);
  $("btnAutoHarvest").addEventListener("click", async () => {
    const btn = $("btnAutoHarvest");
    btn.disabled = true;
    btn.textContent = "全自动收割与自愈中（不跳页）…";
    try {
      const res = await sendBg({ type: "AUTO_HARVEST_LOGGED_IN" });
      await loadAll(true);
      const parts = [];
      if (res.importedCount) parts.push(`本机新导入 ${res.importedCount} 家`);
      if ((res.healedModels || []).length) parts.push(`模型自愈 ${res.healedModels.length} 家`);
      if ((res.harvested || []).length) parts.push(`已登录采入 ${res.harvested.length} 家`);
      toast(parts.length ? `✓ 全自动完成：${parts.join(" · ")}` : "✓ 本机与已登录平台均已最新可用");
    } catch (err) {
      toast(err.message || "全自动收割失败", true);
    } finally {
      btn.disabled = false;
      btn.textContent = "🤖 一键全自动收割（本机 + 已登录平台 + 模型自愈）";
    }
  });

  $("btnPickCn").addEventListener("click", () => {
    const connected = getConnectedPids();
    state.picked.clear();
    getOrderedRecipes().filter((p) => p.cnDirect && !connected.has(p.providerId)).forEach((p) => state.picked.add(p.providerId));
    state.didInitPick = true;
    renderClaimPane();
  });
  $("btnPickAll").addEventListener("click", () => {
    const connected = getConnectedPids();
    state.picked.clear();
    getOrderedRecipes().filter((p) => !connected.has(p.providerId)).forEach((p) => state.picked.add(p.providerId));
    state.didInitPick = true;
    renderClaimPane();
  });
  $("btnCloseBgTabs").addEventListener("click", async () => {
    await sendBg({ type: "MULTI_CLOSE" });
    state.rows = {};
    renderClaimPane();
    toast("已关闭扩展打开的后台临时页");
  });

  // Topbar actions
  $("btnTheme").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    chrome.storage.local.set({ ts_theme: next }).catch(() => {});
  });
  $("btnOpenFull").addEventListener("click", () => {
    chrome.tabs.create({ url: `${API_BASE}/`, active: true });
  });
  $("btnCopyAi").addEventListener("click", async () => {
    const txt = state.boot?.agentManifest?.copyPromptForAi || `${API_BASE}/llms.txt`;
    await navigator.clipboard.writeText(txt);
    toast("已复制给 AI 的免费算力说明");
  });
  $("btnRetryGateway").addEventListener("click", () => loadAll(false));

  // Tab switch
  document.querySelectorAll(".sp-tab[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchSideTab(btn.dataset.tab));
  });

  // Billing tab controls
  $("spPaidFallbackChk").addEventListener("change", () => {
    saveSpBudget({ paidFallbackEnabled: $("spPaidFallbackChk").checked });
  });
  document.querySelectorAll("[data-sp-cap]").forEach((btn) => {
    btn.addEventListener("click", () => saveSpBudget({ dailyPaidBudgetCny: Number(btn.dataset.spCap) }));
  });
  $("spBillFilters").querySelectorAll("[data-sbf]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.billFilter = btn.dataset.sbf;
      $("spBillFilters").querySelectorAll("[data-sbf]").forEach((b) => b.classList.toggle("checked", b === btn));
      renderBillingPane();
    });
  });
  $("btnSpBillRefreshAll").addEventListener("click", () => $("btnRefreshPool").click());

  // Pool tab controls
  $("btnRefreshPool").addEventListener("click", async () => {
    const btn = $("btnRefreshPool");
    btn.disabled = true;
    btn.textContent = "自愈核验中…";
    try {
      const d = await api("/api/auto/sync", "POST", { includeHealthy: true });
      if (state.boot) {
        state.boot.accounts = d.accounts;
        state.boot.summary = d.summary;
        state.boot.agentManifest = d.agentManifest;
        if (d.billing) state.boot.billing = d.billing;
      }
      renderAll();
      const healedN = (d.healedModels || []).length;
      toast(`已同步：${d.available}/${d.checked} 家可用` + (healedN ? `（自动修复 ${healedN} 个模型）` : ""));
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "刷新余额";
    }
  });
  $("btnCopyBase").addEventListener("click", async () => {
    await navigator.clipboard.writeText(`${API_BASE}/v1`);
    toast("已复制 http://127.0.0.1:8789/v1");
  });
  $("btnQuickKeyAdd").addEventListener("click", async () => {
    const val = $("spQuickKey").value.trim();
    if (!val) return toast("请先粘贴 API Key", true);
    const btn = $("btnQuickKeyAdd");
    btn.disabled = true;
    btn.textContent = "核验中";
    try {
      const res = await api("/api/auth/quick", "POST", { keys: val });
      if (state.boot && res.accounts) {
        state.boot.accounts = res.accounts;
        state.boot.summary = res.summary;
        state.boot.agentManifest = res.agentManifest;
      }
      if (res.authorizedCount > 0) $("spQuickKey").value = "";
      renderAll();
      const r0 = (res.results || [])[0] || {};
      toast(r0.ok ? `✓ ${r0.providerName} 入池：${r0.balanceHeadline}` : (r0.error || "授权失败"), !r0.ok);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "授权";
    }
  });

  await loadAll(true);
  setInterval(pollActiveRows, 2500);
}

init();

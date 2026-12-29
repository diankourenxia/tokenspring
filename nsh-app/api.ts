import { Storage } from "nsh";

export const DEFAULT_GATEWAY_URL = "http://127.0.0.1:8789";
const STORAGE_KEY_URL = "tokenspring_gateway_url_v1";

let currentBase = DEFAULT_GATEWAY_URL;

export function getGatewayUrl(): string {
  return currentBase;
}

export function setGatewayUrl(next: string): string {
  const clean = (next || "").trim().replace(/\/+$/, "");
  if (clean && /^https?:\/\//i.test(clean)) {
    currentBase = clean;
    try {
      Storage.setItem(STORAGE_KEY_URL, clean).catch(() => {});
    } catch {
      // ignore in headless test
    }
  }
  return currentBase;
}

export async function restoreGatewayUrl(): Promise<string> {
  try {
    const saved = await Storage.getItem(STORAGE_KEY_URL);
    if (saved && /^https?:\/\//i.test(saved.trim())) {
      currentBase = saved.trim().replace(/\/+$/, "");
    }
  } catch {
    // ignore
  }
  return currentBase;
}

export interface PoolSummary {
  totalAccounts: number;
  enabledAccounts: number;
  inPoolAccounts: number;
  healthyAccounts: number;
  cooldownAccounts: number;
  errorAccounts?: number;
  providersCovered: number;
  callsToday: number;
  tokensToday?: number;
  dailyCapacity: number;
  remainingCapacity: number;
  remainingPct?: number;
}

export interface AccountModelQuality {
  id: string;
  tier: string;
  score?: number;
  reason?: string;
  blocked?: boolean;
}

export interface AccountItem {
  id: string;
  providerId: string;
  providerName?: string;
  alias: string;
  region?: string;
  regionLabel?: string;
  cnDirect?: boolean;
  defaultModel: string;
  models?: string[];
  dailyLimit: number;
  usedToday?: number;
  remainingToday?: number;
  remainingPct?: number;
  enabled: boolean;
  inPool: boolean;
  effectiveStatus?: string;
  lastStatus?: string;
  lastLatencyMs?: number;
  ewmaLatencyMs?: number;
  cooldownRemainingSec?: number;
  qualityTier?: string;
  modelsWithQuality?: AccountModelQuality[];
  balanceInfo?: {
    checked?: boolean;
    headline?: string;
    detail?: string;
    isFreeAvailable?: boolean;
  };
}

export interface SavingsCardStats {
  ok: boolean;
  day?: string;
  totalCalls: number;
  totalSuccess: number;
  successRatePct: number;
  totalTokens: number;
  tokensLabel: string;
  callsToday: number;
  activeFreeChannels: number;
  providersCovered: number;
  remainingCapacityToday: number;
  paidSpentCnyToday: number;
  estimatedSavedUsd: number;
  estimatedSavedCny: number;
  topProviders: Array<{
    providerId: string;
    name: string;
    defaultModel: string;
    totalCalls: number;
    qualityTier: string;
  }>;
  shareTextZh: string;
  shareTextEn: string;
}

export interface GatewaySnapshot {
  online: boolean;
  engine: "rust-axum" | "python" | "offline";
  version?: string;
  summary: PoolSummary;
  accounts: AccountItem[];
  copyPromptForAi: string;
  savings: SavingsCardStats | null;
  error?: string;
}

export interface ChatResult {
  ok: boolean;
  text: string;
  provider: string;
  model: string;
  engine: string;
  latencyMs: number;
  error?: string;
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${currentBase}${path}`;
  const resp = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  const text = await resp.text();
  let parsed: any = {};
  try {
    parsed = text ? JSON.parse(text) : {};
  } catch {
    parsed = { ok: false, error: text.slice(0, 200) };
  }
  if (!resp.ok) {
    const errMsg =
      (typeof parsed?.error === "string" ? parsed.error : parsed?.error?.message) ||
      `HTTP ${resp.status}`;
    throw new Error(errMsg);
  }
  return parsed as T;
}

function emptySummary(): PoolSummary {
  return {
    totalAccounts: 0,
    enabledAccounts: 0,
    inPoolAccounts: 0,
    healthyAccounts: 0,
    cooldownAccounts: 0,
    providersCovered: 0,
    callsToday: 0,
    dailyCapacity: 0,
    remainingCapacity: 0,
  };
}

export async function loadGatewaySnapshot(): Promise<GatewaySnapshot> {
  try {
    const health = await fetchJson<any>("/health");
    const engine: "rust-axum" | "python" =
      health?.engine === "rust-axum" ? "rust-axum" : "python";

    let accounts: AccountItem[] = [];
    let summary: PoolSummary = health?.summary || emptySummary();
    let copyPromptForAi = `${currentBase}/llms.txt`;
    let savings: SavingsCardStats | null = null;

    if (engine === "python") {
      try {
        const boot = await fetchJson<any>("/api/bootstrap");
        if (Array.isArray(boot?.accounts)) accounts = boot.accounts;
        if (boot?.summary) summary = boot.summary;
        if (boot?.agentManifest?.copyPromptForAi) {
          copyPromptForAi = String(boot.agentManifest.copyPromptForAi);
        }
      } catch {
        const accRes = await fetchJson<any>("/api/accounts");
        if (Array.isArray(accRes?.accounts)) accounts = accRes.accounts;
        if (accRes?.summary) summary = accRes.summary;
      }
      try {
        savings = await fetchJson<SavingsCardStats>("/api/stats/savings-card");
      } catch {
        savings = null;
      }
    } else {
      // Standalone Rust single-binary mode: reads /api/accounts cleanly
      try {
        const accRes = await fetchJson<any>("/api/accounts");
        if (Array.isArray(accRes?.accounts)) accounts = accRes.accounts;
        if (accRes?.summary) summary = accRes.summary;
      } catch {
        // keep summary from /health
      }
    }

    return {
      online: true,
      engine,
      version: String(health?.version || "1.3.0"),
      summary,
      accounts,
      copyPromptForAi,
      savings,
    };
  } catch (err: any) {
    return {
      online: false,
      engine: "offline",
      summary: emptySummary(),
      accounts: [],
      copyPromptForAi: `${currentBase}/llms.txt`,
      savings: null,
      error: String(err?.message || "无法连接本地算力泉网关"),
    };
  }
}

export async function refreshAllBalances(): Promise<{ ok: boolean; available?: number; checked?: number; error?: string }> {
  return fetchJson("/api/balance/refresh-all", { method: "POST", body: "{}" });
}

export async function probeAccount(accountId: string): Promise<{ ok: boolean; latencyMs?: number; error?: string }> {
  return fetchJson("/api/accounts/probe", {
    method: "POST",
    body: JSON.stringify({ id: accountId }),
  });
}

export async function quickAuthorizeKey(apiKey: string, alias?: string): Promise<{ ok: boolean; providerName?: string; error?: string }> {
  return fetchJson("/api/auth/quick", {
    method: "POST",
    body: JSON.stringify({ apiKey: apiKey.trim(), alias: (alias || "").trim() }),
  });
}

export async function sendTestChat(model: string, prompt: string): Promise<ChatResult> {
  const t0 = Date.now();
  try {
    const resp = await fetch(`${currentBase}/v1/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer sk-tokenspring-local",
        "X-TokenSpring-Priority": "high",
      },
      body: JSON.stringify({
        model,
        stream: false,
        max_tokens: 512,
        messages: [{ role: "user", content: prompt }],
      }),
    });
    const latencyMs = Date.now() - t0;
    const raw = await resp.text();
    let data: any = {};
    try {
      data = raw ? JSON.parse(raw) : {};
    } catch {
      data = {};
    }
    if (!resp.ok) {
      const msg = data?.error?.message || data?.error || `HTTP ${resp.status}`;
      return { ok: false, text: "", provider: "", model: "", engine: "", latencyMs, error: String(msg) };
    }
    const msg = data?.choices?.[0]?.message || {};
    const text = String(msg.content || msg.reasoning_content || msg.reasoning || "(空响应)").trim();
    const meta = data?.x_tokenspring || {};
    return {
      ok: true,
      text,
      provider: String(resp.headers.get("X-TokenSpring-Provider") || meta.providerId || "free-pool"),
      model: String(resp.headers.get("X-TokenSpring-Model") || meta.actualModel || model),
      engine: String(resp.headers.get("X-TokenSpring-Engine") || meta.engine || "python"),
      latencyMs: Number(meta.latencyMs || latencyMs),
    };
  } catch (err: any) {
    return {
      ok: false,
      text: "",
      provider: "",
      model: "",
      engine: "",
      latencyMs: Date.now() - t0,
      error: String(err?.message || "请求失败"),
    };
  }
}

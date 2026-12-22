/**
 * TokenSpring (算力泉) — Zero-Dependency Node ESM Client (Node 18+)
 * =================================================================
 * Local multi-provider free LLM pool gateway client for Node 18+ / TypeScript.
 *
 * Canonical source: `sdk/tokenspring.mjs`
 *
 * Quick start:
 *   import { chat, chatJson, stream, batch, dailyReview, isAvailable } from './sdk/tokenspring.mjs';
 *   const { text, provider, model } = await chat('用一句话介绍算力泉');
 */

export const DEFAULT_BASE_URL = 'http://127.0.0.1:8789';
export const DEFAULT_API_KEY = 'sk-tokenspring-local';
export const DEFAULT_MODEL = 'auto:free';

function normalizeBaseUrl(raw) {
  let u = String(raw || DEFAULT_BASE_URL).trim().replace(/\/+$/, '');
  if (u.endsWith('/v1')) u = u.slice(0, -3);
  return u || DEFAULT_BASE_URL;
}

export function getConfig(overrides = {}) {
  const baseUrl = normalizeBaseUrl(
    overrides.baseUrl || overrides.url || process.env.TOKENSPRING_URL || DEFAULT_BASE_URL,
  );
  const apiKey = String(
    overrides.apiKey ?? process.env.TOKENSPRING_API_KEY ?? DEFAULT_API_KEY,
  ).trim();
  const model = String(
    overrides.model || process.env.TOKENSPRING_MODEL || DEFAULT_MODEL,
  ).trim();
  const timeoutMs = Number(overrides.timeoutMs || 90_000);
  return {
    baseUrl,
    v1Url: `${baseUrl}/v1`,
    apiKey,
    model,
    timeoutMs: Number.isFinite(timeoutMs) && timeoutMs > 0 ? timeoutMs : 90_000,
  };
}

export function buildHeaders(cfg = getConfig(), extra = undefined) {
  const h = { 'Content-Type': 'application/json' };
  if (cfg.apiKey) h.Authorization = `Bearer ${cfg.apiKey}`;
  if (extra && typeof extra === 'object') {
    for (const [k, v] of Object.entries(extra)) {
      if (v !== undefined && v !== null && String(v).trim()) h[k] = String(v).trim();
    }
  }
  return h;
}

function withTimeout(timeoutMs, externalSignal) {
  const signals = [];
  if (externalSignal) signals.push(externalSignal);
  if (timeoutMs > 0 && typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
    signals.push(AbortSignal.timeout(timeoutMs));
  }
  if (signals.length === 0) return undefined;
  if (signals.length === 1) return signals[0];
  if (typeof AbortSignal.any === 'function') return AbortSignal.any(signals);
  return signals[0];
}

async function requestJson(path, { method = 'GET', body, cfg, timeoutMs, signal, headers: extraHeaders } = {}) {
  const c = cfg || getConfig();
  const url = path.startsWith('http') ? path : `${c.baseUrl}${path}`;
  const res = await fetch(url, {
    method,
    headers: buildHeaders(c, extraHeaders),
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal: withTimeout(timeoutMs ?? c.timeoutMs, signal),
  });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : {};
  } catch {
    json = null;
  }
  if (!res.ok) {
    const msg =
      (json && (json.error?.message || json.error || json.message)) ||
      text.slice(0, 240) ||
      `HTTP ${res.status}`;
    const err = new Error(`TokenSpring ${method} ${path} failed (${res.status}): ${msg}`);
    err.status = res.status;
    err.payload = json ?? text;
    throw err;
  }
  return { data: json ?? {}, headers: res.headers, status: res.status };
}

function buildMessages(input, system) {
  let msgs;
  if (Array.isArray(input)) {
    msgs = input.map((m) => ({ ...m }));
  } else {
    msgs = [{ role: 'user', content: String(input ?? '') }];
  }
  if (system && (!msgs.length || msgs[0].role !== 'system')) {
    msgs.unshift({ role: 'system', content: String(system) });
  }
  return msgs;
}

export function extractJson(rawText) {
  const text = String(rawText ?? '').trim();
  if (!text) throw new Error('Empty model response; expected JSON');
  try {
    return JSON.parse(text);
  } catch {
    // continue to fence / bracket extraction
  }
  const fenceMatch = text.match(/```(?:json)?\s*([\s\S]*?)```/i);
  if (fenceMatch && fenceMatch[1]) {
    try {
      return JSON.parse(fenceMatch[1].trim());
    } catch {
      // continue to bracket scan
    }
  }
  const startIdx = (() => {
    const o = text.indexOf('{');
    const a = text.indexOf('[');
    if (o === -1) return a;
    if (a === -1) return o;
    return Math.min(o, a);
  })();
  if (startIdx >= 0) {
    const openCh = text[startIdx];
    const closeCh = openCh === '{' ? '}' : ']';
    let depth = 0;
    let inStr = false;
    let escaped = false;
    for (let i = startIdx; i < text.length; i += 1) {
      const ch = text[i];
      if (inStr) {
        if (escaped) {
          escaped = false;
        } else if (ch === '\\') {
          escaped = true;
        } else if (ch === '"') {
          inStr = false;
        }
        continue;
      }
      if (ch === '"') {
        inStr = true;
      } else if (ch === openCh) {
        depth += 1;
      } else if (ch === closeCh) {
        depth -= 1;
        if (depth === 0) {
          return JSON.parse(text.slice(startIdx, i + 1));
        }
      }
    }
  }
  throw new Error(`Could not parse JSON from model output: ${text.slice(0, 180)}`);
}

export async function health(opts = {}) {
  const cfg = getConfig(opts);
  const { data } = await requestJson('/health', {
    cfg,
    timeoutMs: opts.timeoutMs ?? 3000,
    signal: opts.signal,
  });
  return data;
}

export async function isAvailable(opts = {}) {
  try {
    const h = await health({ ...opts, timeoutMs: opts.timeoutMs ?? 1500 });
    if (!h || !h.ok) return false;
    if (opts.requireHealthy) {
      return Number(h.summary?.healthyAccounts || 0) > 0;
    }
    return true;
  } catch {
    return false;
  }
}

export async function models(opts = {}) {
  const cfg = getConfig(opts);
  const { data } = await requestJson('/v1/models', { cfg, timeoutMs: opts.timeoutMs ?? 10_000, signal: opts.signal });
  return data;
}

export async function manifest(opts = {}) {
  const cfg = getConfig(opts);
  const { data } = await requestJson('/api/agent/manifest', { cfg, timeoutMs: opts.timeoutMs ?? 10_000, signal: opts.signal });
  return data;
}

export async function llmsTxt(opts = {}) {
  const cfg = getConfig(opts);
  const res = await fetch(`${cfg.baseUrl}/llms.txt`, {
    headers: buildHeaders(cfg),
    signal: withTimeout(opts.timeoutMs ?? 10_000, opts.signal),
  });
  if (!res.ok) throw new Error(`TokenSpring GET /llms.txt failed (${res.status})`);
  return res.text();
}

function buildChatPayload(input, opts, cfg, isStream) {
  const payload = {
    model: opts.model || cfg.model || DEFAULT_MODEL,
    messages: buildMessages(input, opts.system),
    stream: Boolean(isStream),
  };
  if (opts.temperature !== undefined) payload.temperature = opts.temperature;
  const maxTokens = opts.maxTokens ?? opts.max_tokens;
  if (maxTokens !== undefined) payload.max_tokens = maxTokens;
  if (opts.topP !== undefined || opts.top_p !== undefined) payload.top_p = opts.topP ?? opts.top_p;
  if (opts.tools !== undefined) payload.tools = opts.tools;
  if (opts.toolChoice !== undefined || opts.tool_choice !== undefined) {
    payload.tool_choice = opts.toolChoice ?? opts.tool_choice;
  }
  if (opts.responseFormat !== undefined || opts.response_format !== undefined) {
    payload.response_format = opts.responseFormat ?? opts.response_format;
  }
  if (opts.stop !== undefined) payload.stop = opts.stop;
  if (opts.seed !== undefined) payload.seed = opts.seed;
  if (opts.extra && typeof opts.extra === 'object') {
    Object.assign(payload, opts.extra);
  }
  return payload;
}

export async function chat(input, opts = {}) {
  const cfg = getConfig(opts);
  const payload = buildChatPayload(input, opts, cfg, false);
  const reqHeaders = opts.priority ? { 'X-TokenSpring-Priority': opts.priority } : undefined;
  const { data, headers } = await requestJson('/v1/chat/completions', {
    method: 'POST',
    body: payload,
    cfg,
    headers: reqHeaders,
    timeoutMs: opts.timeoutMs ?? cfg.timeoutMs,
    signal: opts.signal,
  });
  const choice = Array.isArray(data.choices) && data.choices[0] ? data.choices[0] : {};
  const msg = choice.message || {};
  const content = typeof msg.content === 'string' ? msg.content : '';
  const reasoning = String(msg.reasoning_content || msg.reasoning || '');
  const route = data.x_tokenspring || data.x_cockpit || {};
  return {
    text: content || reasoning,
    content,
    reasoning,
    toolCalls: msg.tool_calls || null,
    finishReason: choice.finish_reason || null,
    model: route.actualModel || headers.get('x-tokenspring-model') || data.model || payload.model,
    provider: route.providerId || headers.get('x-tokenspring-provider') || '',
    account: route.routedAlias || headers.get('x-tokenspring-account') || '',
    billing: route.billing || headers.get('x-tokenspring-billing') || 'free',
    usage: data.usage || null,
    route,
    raw: data,
  };
}

export async function chatJson(input, opts = {}) {
  const retries = Number.isInteger(opts.retries) ? opts.retries : 1;
  const baseSystem = String(opts.system || '').trim();
  const jsonRule = 'Return ONLY valid JSON with no markdown prose outside the JSON object or array.';
  const system = baseSystem
    ? (baseSystem.toLowerCase().includes('json') ? baseSystem : `${baseSystem}\n${jsonRule}`)
    : jsonRule;

  let currentInput = input;
  let lastErr = null;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    const res = await chat(currentInput, {
      ...opts,
      system,
      temperature: opts.temperature ?? 0.1,
    });
    try {
      const data = extractJson(res.text);
      return { ...res, data };
    } catch (err) {
      lastErr = err;
      if (attempt < retries) {
        currentInput = [
          ...buildMessages(input, system),
          { role: 'assistant', content: res.text || '' },
          { role: 'user', content: 'Your previous reply was not valid JSON. Output ONLY valid RFC 8259 JSON.' },
        ];
      }
    }
  }
  throw lastErr;
}

export async function* stream(input, opts = {}) {
  const cfg = getConfig(opts);
  const payload = buildChatPayload(input, opts, cfg, true);
  const reqHeaders = opts.priority ? { 'X-TokenSpring-Priority': opts.priority } : undefined;
  const res = await fetch(`${cfg.baseUrl}/v1/chat/completions`, {
    method: 'POST',
    headers: buildHeaders(cfg, reqHeaders),
    body: JSON.stringify(payload),
    signal: withTimeout(opts.timeoutMs ?? cfg.timeoutMs, opts.signal),
  });
  if (!res.ok) {
    const errText = await res.text();
    const err = new Error(`TokenSpring stream failed (${res.status}): ${errText.slice(0, 240)}`);
    err.status = res.status;
    throw err;
  }
  if (!res.body) throw new Error('TokenSpring stream response has no readable body');

  const hdrProvider = res.headers.get('x-tokenspring-provider') || '';
  const hdrModel = res.headers.get('x-tokenspring-model') || '';
  const hdrBilling = res.headers.get('x-tokenspring-billing') || 'free';

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() || '';
      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line || line.startsWith(':') || !line.startsWith('data:')) continue;
        const dataStr = line.slice(5).trim();
        if (!dataStr || dataStr === '[DONE]') return;
        let obj;
        try {
          obj = JSON.parse(dataStr);
        } catch {
          continue;
        }
        const choice = Array.isArray(obj.choices) && obj.choices[0] ? obj.choices[0] : {};
        const deltaObj = choice.delta || {};
        yield {
          delta: typeof deltaObj.content === 'string' ? deltaObj.content : '',
          reasoning: String(deltaObj.reasoning_content || deltaObj.reasoning || ''),
          toolCalls: deltaObj.tool_calls || null,
          finishReason: choice.finish_reason || null,
          usage: obj.usage || null,
          provider: hdrProvider,
          model: hdrModel || obj.model || payload.model,
          billing: hdrBilling,
          raw: obj,
        };
      }
    }
  } finally {
    reader.releaseLock();
  }
}

export async function batch(inputs, opts = {}) {
  const cfg = getConfig(opts);
  const startPayload = {
    name: opts.name || 'sdk-batch',
    routeModel: opts.model || opts.routeModel || cfg.model || DEFAULT_MODEL,
    promptTemplate: opts.promptTemplate || '{{input}}',
    systemPrompt: opts.system || opts.systemPrompt || '',
    inputs: Array.isArray(inputs) ? inputs : String(inputs || ''),
    concurrency: opts.concurrency ?? 3,
    maxTokens: opts.maxTokens ?? opts.max_tokens ?? 800,
    temperature: opts.temperature ?? 0.4,
  };
  if (opts.accountIds) startPayload.accountIds = opts.accountIds;

  const { data: started } = await requestJson('/api/batch/start', {
    method: 'POST',
    body: startPayload,
    cfg,
    timeoutMs: 30_000,
    signal: opts.signal,
  });
  if (!started.ok || !started.job?.id) {
    throw new Error(started.error || 'Failed to start TokenSpring batch job');
  }

  const jobId = started.job.id;
  if (opts.wait === false) return started.job;

  const pollMs = Math.max(250, Number(opts.pollMs || 1000));
  const deadline = Date.now() + Number(opts.timeoutMs || 600_000);
  let latest = started.job;
  while (latest.status === 'running' || latest.status === 'pending' || latest.status === 'queued') {
    if (Date.now() > deadline) {
      throw new Error(`TokenSpring batch job ${jobId} timed out after ${opts.timeoutMs || 600_000}ms`);
    }
    await new Promise((r) => setTimeout(r, pollMs));
    const { data: poll } = await requestJson(`/api/batch/job?id=${encodeURIComponent(jobId)}`, {
      cfg,
      timeoutMs: 15_000,
      signal: opts.signal,
    });
    if (poll.job) {
      latest = poll.job;
      if (typeof opts.onProgress === 'function') opts.onProgress(latest);
    }
  }
  return latest;
}

export async function arena(prompt, opts = {}) {
  const cfg = getConfig(opts);
  const body = {
    prompt: String(prompt || ''),
    systemPrompt: opts.system || opts.systemPrompt || '',
    maxTokens: opts.maxTokens ?? opts.max_tokens ?? 700,
    temperature: opts.temperature ?? 0.5,
  };
  if (opts.targets) body.targets = opts.targets;
  const { data } = await requestJson('/api/arena/run', {
    method: 'POST',
    body,
    cfg,
    timeoutMs: opts.timeoutMs ?? 120_000,
    signal: opts.signal,
  });
  return data;
}

export async function dailyReview(opts = {}) {
  const cfg = getConfig(opts);
  const fmt = String(opts.format || 'json').toLowerCase();
  const params = new URLSearchParams();
  if (opts.date) params.set('date', String(opts.date));
  params.set('format', fmt);
  if (opts.save) params.set('save', '1');
  const q = params.toString();
  if (fmt === 'md' || fmt === 'markdown') {
    const res = await fetch(`${cfg.baseUrl}/api/review/daily?${q}`, {
      headers: buildHeaders(cfg),
      signal: withTimeout(opts.timeoutMs ?? 15_000, opts.signal),
    });
    if (!res.ok) throw new Error(`TokenSpring dailyReview failed (${res.status}): ${await res.text()}`);
    return res.text();
  }
  const { data } = await requestJson(`/api/review/daily?${q}`, {
    cfg,
    timeoutMs: opts.timeoutMs ?? 15_000,
    signal: opts.signal,
  });
  return data;
}

export async function listReviews(opts = {}) {
  const cfg = getConfig(opts);
  const limit = Number(opts.limit || 30);
  const { data } = await requestJson(`/api/reviews?limit=${encodeURIComponent(limit)}`, {
    cfg,
    timeoutMs: opts.timeoutMs ?? 10_000,
    signal: opts.signal,
  });
  return data;
}

export function createClient(defaults = {}) {
  const merge = (opts = {}) => ({ ...defaults, ...opts });
  return {
    config: getConfig(defaults),
    health: (opts) => health(merge(opts)),
    isAvailable: (opts) => isAvailable(merge(opts)),
    models: (opts) => models(merge(opts)),
    manifest: (opts) => manifest(merge(opts)),
    llmsTxt: (opts) => llmsTxt(merge(opts)),
    chat: (input, opts) => chat(input, merge(opts)),
    chatJson: (input, opts) => chatJson(input, merge(opts)),
    stream: (input, opts) => stream(input, merge(opts)),
    batch: (inputs, opts) => batch(inputs, merge(opts)),
    arena: (prompt, opts) => arena(prompt, merge(opts)),
    dailyReview: (opts) => dailyReview(merge(opts)),
    listReviews: (opts) => listReviews(merge(opts)),
  };
}

export default {
  DEFAULT_BASE_URL,
  DEFAULT_API_KEY,
  DEFAULT_MODEL,
  getConfig,
  buildHeaders,
  extractJson,
  health,
  isAvailable,
  models,
  manifest,
  llmsTxt,
  chat,
  chatJson,
  stream,
  batch,
  arena,
  dailyReview,
  listReviews,
  createClient,
};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

pub const RETIRED_OR_PAID_PROVIDERS: &[&str] = &[
    "deepseek",
    "moonshot",
    "huggingface",
    "mistral",
    "runcrate",
    "aihubmix",
    "cerebras",
    "sambanova",
    "infron",
    "llm7-io",
    "aion-labs",
    "axforge",
    "ollama-cloud",
];

pub const DIRECT_CN_HOSTS: &[&str] = &[
    "bigmodel.cn",
    "siliconflow.cn",
    "aliyuncs.com",
    "modelscope.cn",
    "volces.com",
    "moonshot.cn",
    "deepseek.com",
    "minimax.chat",
    "minimaxi.com",
    "baidubce.com",
    "hunyuan.cloud.tencent.com",
    "tencentmaas.com",
    "developer.amd.com.cn",
    "xf-yun.com",
    "sensenova.cn",
    "qnaigc.com",
    "moark.com",
    "longcat.chat",
    "xiaomimimo.com",
    "modelarts-maas.com",
    "yingsuan.top",
    "127.0.0.1",
    "localhost",
];

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PoolFile {
    #[serde(default)]
    pub schema_version: u32,
    #[serde(default)]
    pub updated_at: String,
    #[serde(default)]
    pub accounts: Vec<Account>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Account {
    pub id: String,
    #[serde(default)]
    pub provider_id: String,
    #[serde(default)]
    pub provider_name: String,
    #[serde(default)]
    pub alias: String,
    #[serde(default)]
    pub region: String,
    #[serde(default)]
    pub cn_direct: bool,
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    pub api_key: String,
    #[serde(default)]
    pub default_model: String,
    #[serde(default)]
    pub models: Vec<String>,
    #[serde(default)]
    pub exhausted_models: HashMap<String, f64>,
    #[serde(default = "default_daily_limit")]
    pub daily_limit: i64,
    #[serde(default = "default_rpm_limit")]
    pub rpm_limit: i64,
    #[serde(default = "default_priority")]
    pub priority: i64,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_true")]
    pub in_pool: bool,
    #[serde(default)]
    pub paid_fallback_allowed: bool,
    #[serde(default)]
    pub extra_headers: HashMap<String, String>,
    #[serde(default)]
    pub capabilities: Vec<String>,
    #[serde(default)]
    pub used_today: i64,
    #[serde(default)]
    pub total_calls: i64,
    #[serde(default)]
    pub total_success: i64,
    #[serde(default)]
    pub total_tokens: i64,
    #[serde(default)]
    pub last_latency_ms: i64,
    #[serde(default)]
    pub ewma_latency_ms: i64,
    #[serde(default)]
    pub last_status: String,
    #[serde(default)]
    pub consecutive_failures: i64,
    #[serde(default)]
    pub cooldown_until: f64,
}

fn default_daily_limit() -> i64 {
    500
}
fn default_rpm_limit() -> i64 {
    20
}
fn default_priority() -> i64 {
    70
}
fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Settings {
    #[serde(default = "default_true")]
    pub gateway_enabled: bool,
    #[serde(default = "default_api_key")]
    pub gateway_api_key: String,
    #[serde(default)]
    pub require_auth: bool,
    #[serde(default = "default_strategy")]
    pub strategy: String,
    #[serde(default = "default_cd_429")]
    pub cooldown_seconds_429: u64,
    #[serde(default = "default_cd_err")]
    pub cooldown_seconds_error: u64,
    #[serde(default = "default_max_retries")]
    pub max_retries: usize,
    #[serde(default = "default_timeout_sec")]
    pub request_timeout_sec: u64,
    #[serde(default)]
    pub paid_fallback_enabled: bool,
    #[serde(default = "default_aliases")]
    pub model_aliases: HashMap<String, String>,
}

fn default_api_key() -> String {
    "sk-tokenspring-local".to_string()
}
fn default_strategy() -> String {
    "daily_quota_first".to_string()
}
fn default_cd_429() -> u64 {
    90
}
fn default_cd_err() -> u64 {
    45
}
fn default_max_retries() -> usize {
    4
}
fn default_timeout_sec() -> u64 {
    45
}
fn default_aliases() -> HashMap<String, String> {
    let mut m = HashMap::new();
    for k in ["claude-*", "gpt-4*", "gpt-5*", "o1*", "o3*", "o4*", "codex*"] {
        m.insert(k.to_string(), "auto:agent".to_string());
    }
    m
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            gateway_enabled: true,
            gateway_api_key: default_api_key(),
            require_auth: false,
            strategy: default_strategy(),
            cooldown_seconds_429: default_cd_429(),
            cooldown_seconds_error: default_cd_err(),
            max_retries: default_max_retries(),
            request_timeout_sec: default_timeout_sec(),
            paid_fallback_enabled: false,
            model_aliases: default_aliases(),
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct RuntimeChannelState {
    pub in_flight: i64,
    pub cooldown_until: f64,
    pub consecutive_failures: i64,
    pub ewma_latency_ms: i64,
    pub calls_ok: u64,
    pub calls_err: u64,
    pub tokens_total: u64,
    pub last_status: String,
    pub last_error: String,
}

#[derive(Debug)]
struct CachedFiles {
    pool_mtime: Option<SystemTime>,
    settings_mtime: Option<SystemTime>,
    accounts: Vec<Account>,
    settings: Settings,
}

pub struct PoolStore {
    pub data_dir: PathBuf,
    cache: RwLock<CachedFiles>,
    runtime: RwLock<HashMap<String, RuntimeChannelState>>,
    pub rr_counter: AtomicU64,
    pub total_requests: AtomicU64,
    pub total_failovers: AtomicU64,
    pub total_in_flight: AtomicU64,
}

pub fn now_unix_f64() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn is_retired_or_paid(provider_id: &str) -> bool {
    let low = provider_id.trim().to_ascii_lowercase();
    RETIRED_OR_PAID_PROVIDERS.iter().any(|p| *p == low)
}

pub fn is_cn_direct_host(url: &str) -> bool {
    let lower = url.to_ascii_lowercase();
    let host = lower
        .split("://")
        .nth(1)
        .unwrap_or(&lower)
        .split('/')
        .next()
        .unwrap_or("")
        .split(':')
        .next()
        .unwrap_or("");
    DIRECT_CN_HOSTS
        .iter()
        .any(|d| host == *d || host.ends_with(&format!(".{d}")))
}

pub fn mask_secret(key: &str) -> String {
    let k = key.trim();
    if k.is_empty() {
        return String::new();
    }
    if k.len() <= 8 {
        return "••••".to_string();
    }
    format!("{}••••{}", &k[..4], &k[k.len() - 4..])
}

pub fn is_trusted_origin(origin: &str) -> bool {
    let raw = origin.trim();
    if raw.is_empty() {
        return true;
    }
    let low = raw.to_ascii_lowercase();
    let trimmed = low.trim_end_matches('/');
    if trimmed.starts_with("chrome-extension://")
        || trimmed.starts_with("moz-extension://")
        || trimmed.starts_with("safari-web-extension://")
        || trimmed == "tauri://localhost"
        || trimmed == "https://tauri.localhost"
        || trimmed == "http://tauri.localhost"
    {
        return true;
    }
    if let Ok(extra) = std::env::var("TOKENSPRING_ALLOWED_ORIGINS") {
        for item in extra.split(',') {
            let candidate = item.trim().to_ascii_lowercase();
            let candidate = candidate.trim_end_matches('/');
            if candidate == "*" || (!candidate.is_empty() && candidate == trimmed) {
                return true;
            }
        }
    }
    if let Some(rest) = trimmed
        .strip_prefix("http://")
        .or_else(|| trimmed.strip_prefix("https://"))
    {
        let authority = rest.split('/').next().unwrap_or("");
        if authority == "localhost"
            || authority.starts_with("localhost:")
            || authority == "127.0.0.1"
            || authority.starts_with("127.0.0.1:")
            || authority == "[::1]"
            || authority.starts_with("[::1]:")
        {
            return true;
        }
    }
    false
}

impl PoolStore {
    pub fn new(data_dir: PathBuf) -> Arc<Self> {
        let store = Arc::new(Self {
            data_dir,
            cache: RwLock::new(CachedFiles {
                pool_mtime: None,
                settings_mtime: None,
                accounts: Vec::new(),
                settings: Settings::default(),
            }),
            runtime: RwLock::new(HashMap::new()),
            rr_counter: AtomicU64::new(0),
            total_requests: AtomicU64::new(0),
            total_failovers: AtomicU64::new(0),
            total_in_flight: AtomicU64::new(0),
        });
        store.reload_if_changed();
        store
    }

    pub fn from_in_memory(accounts: Vec<Account>, settings: Settings) -> Arc<Self> {
        Arc::new(Self {
            data_dir: PathBuf::from("/nonexistent-tokenspring-test"),
            cache: RwLock::new(CachedFiles {
                pool_mtime: None,
                settings_mtime: None,
                accounts,
                settings,
            }),
            runtime: RwLock::new(HashMap::new()),
            rr_counter: AtomicU64::new(0),
            total_requests: AtomicU64::new(0),
            total_failovers: AtomicU64::new(0),
            total_in_flight: AtomicU64::new(0),
        })
    }

    fn file_mtime(path: &Path) -> Option<SystemTime> {
        std::fs::metadata(path).ok().and_then(|m| m.modified().ok())
    }

    pub fn reload_if_changed(&self) {
        let pool_path = self.data_dir.join("pool.json");
        let settings_path = self.data_dir.join("settings.json");
        let pool_m = Self::file_mtime(&pool_path);
        let set_m = Self::file_mtime(&settings_path);

        let needs_reload = {
            let guard = self.cache.read().unwrap();
            (pool_m.is_some() && pool_m != guard.pool_mtime)
                || (set_m.is_some() && set_m != guard.settings_mtime)
        };
        if !needs_reload {
            return;
        }

        let mut guard = self.cache.write().unwrap();
        if pool_m.is_some() && pool_m != guard.pool_mtime {
            if let Ok(raw) = std::fs::read_to_string(&pool_path) {
                if let Ok(parsed) = serde_json::from_str::<PoolFile>(&raw) {
                    guard.accounts = parsed.accounts;
                    guard.pool_mtime = pool_m;
                }
            }
        }
        if set_m.is_some() && set_m != guard.settings_mtime {
            if let Ok(raw) = std::fs::read_to_string(&settings_path) {
                if let Ok(parsed) = serde_json::from_str::<Settings>(&raw) {
                    guard.settings = parsed;
                    guard.settings_mtime = set_m;
                }
            }
        }
    }

    pub fn snapshot(&self) -> (Vec<Account>, Settings) {
        self.reload_if_changed();
        let guard = self.cache.read().unwrap();
        (guard.accounts.clone(), guard.settings.clone())
    }

    pub fn runtime_state(&self, account_id: &str) -> RuntimeChannelState {
        self.runtime
            .read()
            .unwrap()
            .get(account_id)
            .cloned()
            .unwrap_or_default()
    }

    pub fn acquire_channel(&self, account_id: &str) {
        self.total_in_flight.fetch_add(1, Ordering::Relaxed);
        let mut rt = self.runtime.write().unwrap();
        rt.entry(account_id.to_string()).or_default().in_flight += 1;
    }

    pub fn release_channel(&self, account_id: &str) {
        self.total_in_flight.fetch_sub(1, Ordering::Relaxed);
        let mut rt = self.runtime.write().unwrap();
        if let Some(entry) = rt.get_mut(account_id) {
            entry.in_flight = (entry.in_flight - 1).max(0);
        }
    }

    pub fn record_outcome(
        &self,
        account_id: &str,
        ok: bool,
        latency_ms: i64,
        tokens: u64,
        error: &str,
        cooldown_sec: u64,
    ) {
        let mut rt = self.runtime.write().unwrap();
        let entry = rt.entry(account_id.to_string()).or_default();
        if ok {
            entry.calls_ok += 1;
            entry.tokens_total += tokens;
            entry.consecutive_failures = 0;
            entry.cooldown_until = 0.0;
            entry.last_status = "healthy".to_string();
            entry.last_error.clear();
            if latency_ms > 0 {
                let capped = latency_ms.min(20_000);
                entry.ewma_latency_ms = if entry.ewma_latency_ms <= 0 {
                    capped
                } else if latency_ms < entry.ewma_latency_ms {
                    (entry.ewma_latency_ms + latency_ms) / 2
                } else {
                    (entry.ewma_latency_ms * 3 + capped) / 4
                };
            }
        } else {
            entry.calls_err += 1;
            entry.consecutive_failures += 1;
            entry.last_error = error.chars().take(200).collect();
            if cooldown_sec > 0 {
                entry.cooldown_until = now_unix_f64() + cooldown_sec as f64;
                entry.last_status = "cooldown".to_string();
            } else {
                entry.last_status = "error".to_string();
            }
        }
    }

    pub fn sanitized_accounts_ui(&self) -> Vec<Value> {
        let (accounts, _) = self.snapshot();
        let now = now_unix_f64();
        let rt = self.runtime.read().unwrap();
        accounts
            .into_iter()
            .map(|a| {
                let st = rt.get(&a.id);
                let cd_until = st
                    .map(|s| s.cooldown_until.max(a.cooldown_until))
                    .unwrap_or(a.cooldown_until);
                let cd_rem = ((cd_until - now).max(0.0)) as i64;
                let eff_status = if cd_rem > 0 {
                    "cooldown".to_string()
                } else if let Some(s) = st {
                    if !s.last_status.is_empty() {
                        s.last_status.clone()
                    } else if a.last_status.is_empty() {
                        "untested".to_string()
                    } else {
                        a.last_status.clone()
                    }
                } else if a.last_status.is_empty() {
                    "untested".to_string()
                } else {
                    a.last_status.clone()
                };
                let used = a.used_today + st.map(|s| s.calls_ok as i64).unwrap_or(0);
                let rem = (a.daily_limit - used).max(0);
                json!({
                    "id": a.id,
                    "providerId": a.provider_id,
                    "providerName": a.provider_name,
                    "alias": a.alias,
                    "region": a.region,
                    "cnDirect": a.cn_direct,
                    "baseUrl": a.base_url,
                    "hasKey": !a.api_key.trim().is_empty(),
                    "maskedKey": mask_secret(&a.api_key),
                    "defaultModel": a.default_model,
                    "models": a.models,
                    "dailyLimit": a.daily_limit,
                    "rpmLimit": a.rpm_limit,
                    "priority": a.priority,
                    "enabled": a.enabled,
                    "inPool": a.in_pool,
                    "usedToday": used,
                    "remainingToday": rem,
                    "cooldownRemainingSec": cd_rem,
                    "effectiveStatus": eff_status,
                    "ewmaLatencyMs": st.map(|s| if s.ewma_latency_ms > 0 { s.ewma_latency_ms } else { a.ewma_latency_ms }).unwrap_or(a.ewma_latency_ms),
                })
            })
            .collect()
    }

    pub fn summary(&self) -> Value {
        let (accounts, _) = self.snapshot();
        let now = now_unix_f64();
        let rt = self.runtime.read().unwrap();
        let mut enabled = 0;
        let mut in_pool = 0;
        let mut healthy = 0;
        let mut cooldown = 0;
        let mut providers = HashSet::new();
        let mut daily_cap: i64 = 0;
        let mut used_today: i64 = 0;
        for a in &accounts {
            if a.enabled {
                enabled += 1;
                providers.insert(a.provider_id.clone());
                let st = rt.get(&a.id);
                let cd_until = st
                    .map(|s| s.cooldown_until.max(a.cooldown_until))
                    .unwrap_or(a.cooldown_until);
                if cd_until > now {
                    cooldown += 1;
                } else if st.map(|s| s.last_status == "healthy").unwrap_or(false)
                    || a.last_status == "healthy"
                {
                    healthy += 1;
                }
                if a.in_pool {
                    in_pool += 1;
                    daily_cap += a.daily_limit;
                }
                used_today += a.used_today + st.map(|s| s.calls_ok as i64).unwrap_or(0);
            }
        }
        let rem = (daily_cap - used_today).max(0);
        json!({
            "totalAccounts": accounts.len(),
            "enabledAccounts": enabled,
            "inPoolAccounts": in_pool,
            "healthyAccounts": healthy,
            "cooldownAccounts": cooldown,
            "providersCovered": providers.len(),
            "callsToday": used_today,
            "dailyCapacity": daily_cap,
            "remainingCapacity": rem,
            "engineRequests": self.total_requests.load(Ordering::Relaxed),
            "engineFailovers": self.total_failovers.load(Ordering::Relaxed),
            "inFlight": self.total_in_flight.load(Ordering::Relaxed),
        })
    }
}

use crate::store::{is_retired_or_paid, now_unix_f64, Account, PoolStore, Settings};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::atomic::Ordering;

#[derive(Debug, Clone)]
pub struct Candidate {
    pub account: Account,
    pub upstream_model: String,
    pub is_paid_fallback: bool,
}

fn glob_match(pattern: &str, text: &str) -> bool {
    let p = pattern.to_ascii_lowercase();
    let t = text.to_ascii_lowercase();
    if let Some(prefix) = p.strip_suffix('*') {
        return t.starts_with(prefix);
    }
    p == t
}

fn is_weak_agent_model(model_id: &str) -> bool {
    let low = model_id.trim().to_ascii_lowercase();
    if low == "glm-4-flash" {
        return true;
    }
    for tok in ["1.5b", "3b", "4b", "7b", "8b", "9b"] {
        if low.ends_with(&format!("-{tok}"))
            || low.contains(&format!("-{tok}-"))
            || low.contains(&format!("/{tok}"))
        {
            return true;
        }
    }
    false
}

pub fn resolve_model_alias(requested: &str, accounts: &[Account], settings: &Settings) -> String {
    let req = requested.trim();
    if req.is_empty() {
        return "auto:free".to_string();
    }
    if req.starts_with("auto:")
        || req.starts_with("account:")
        || req.starts_with("provider:")
        || req == "auto"
        || req == "free"
        || req.contains("::")
    {
        return req.to_string();
    }
    // Never override if an enabled account explicitly owns this exact model ID
    for a in accounts {
        if !a.enabled {
            continue;
        }
        if a.default_model == req || a.models.iter().any(|m| m == req) {
            return req.to_string();
        }
    }
    for (pat, target) in &settings.model_aliases {
        if glob_match(pat, req) {
            return target.clone();
        }
    }
    req.to_string()
}

fn pick_model(acc: &Account, agent_only: bool, now: f64) -> String {
    let mut ordered: Vec<&str> = Vec::new();
    if !acc.default_model.trim().is_empty() {
        ordered.push(acc.default_model.trim());
    }
    for m in &acc.models {
        let ms = m.trim();
        if !ms.is_empty() && !ordered.contains(&ms) {
            ordered.push(ms);
        }
    }
    for m in ordered {
        if let Some(until) = acc.exhausted_models.get(m) {
            if *until > now {
                continue;
            }
        }
        if agent_only && is_weak_agent_model(m) {
            continue;
        }
        return m.to_string();
    }
    if !agent_only {
        acc.default_model.clone()
    } else {
        String::new()
    }
}

pub fn select_candidates(store: &PoolStore, requested_model: &str) -> Vec<Candidate> {
    let (all_accounts, settings) = store.snapshot();
    let now = now_unix_f64();
    let active: Vec<Account> = all_accounts
        .into_iter()
        .filter(|a| a.enabled && !a.base_url.trim().is_empty() && !a.api_key.trim().is_empty())
        .collect();
    let req = resolve_model_alias(requested_model, &active, &settings);

    if let Some(target_aid) = req.strip_prefix("account:") {
        return active
            .into_iter()
            .filter(|a| a.id == target_aid.trim())
            .map(|a| {
                let m = a.default_model.clone();
                let paid = is_retired_or_paid(&a.provider_id);
                Candidate {
                    account: a,
                    upstream_model: m,
                    is_paid_fallback: paid,
                }
            })
            .collect();
    }

    if let Some(target_pid) = req.strip_prefix("provider:") {
        let pid = target_pid.trim();
        let mut hits: Vec<Candidate> = active
            .into_iter()
            .filter(|a| a.provider_id == pid)
            .map(|a| {
                let m = pick_model(&a, false, now);
                let paid = is_retired_or_paid(&a.provider_id);
                Candidate {
                    account: a,
                    upstream_model: m,
                    is_paid_fallback: paid,
                }
            })
            .collect();
        order_candidates(store, &mut hits, &settings.strategy, now);
        return hits;
    }

    if let Some((pid, model)) = req.split_once("::") {
        let pid = pid.trim();
        let model = model.trim();
        return active
            .into_iter()
            .filter(|a| a.provider_id == pid)
            .map(|a| {
                let paid = is_retired_or_paid(&a.provider_id);
                Candidate {
                    account: a,
                    upstream_model: model.to_string(),
                    is_paid_fallback: paid,
                }
            })
            .collect();
    }

    let is_auto_free = matches!(
        req.as_str(),
        "auto"
            | "free"
            | "auto:free"
            | "auto:strong"
            | "auto:daily-free"
            | "auto:agent"
            | "auto:cn-free"
            | "auto:global-free"
            | "auto:coding-free"
            | "auto:vision-free"
    );

    if is_auto_free {
        let agent_only = req == "auto:agent";
        let mut hits: Vec<Candidate> = active
            .into_iter()
            .filter(|a| a.in_pool && !is_retired_or_paid(&a.provider_id))
            .filter(|a| match req.as_str() {
                "auto:cn-free" => a.cn_direct,
                "auto:global-free" => !a.cn_direct,
                "auto:coding-free" => a.capabilities.iter().any(|c| c == "coding"),
                "auto:vision-free" => a.capabilities.iter().any(|c| c == "vision"),
                "auto:agent" => a.capabilities.iter().any(|c| c == "agent" || c == "tools"),
                _ => true,
            })
            .filter_map(|a| {
                let m = pick_model(&a, agent_only, now);
                if m.is_empty() {
                    None
                } else {
                    Some(Candidate {
                        account: a,
                        upstream_model: m,
                        is_paid_fallback: false,
                    })
                }
            })
            .collect();
        order_candidates(store, &mut hits, &settings.strategy, now);
        return hits;
    }

    // Explicit model ID match across active accounts
    let mut exact: Vec<Candidate> = active
        .into_iter()
        .filter(|a| a.default_model == req || a.models.iter().any(|m| m == &req))
        .map(|a| {
            let paid = is_retired_or_paid(&a.provider_id);
            Candidate {
                account: a,
                upstream_model: req.clone(),
                is_paid_fallback: paid,
            }
        })
        .collect();
    order_candidates(store, &mut exact, &settings.strategy, now);
    exact
}

fn order_candidates(store: &PoolStore, candidates: &mut Vec<Candidate>, strategy: &str, now: f64) {
    let mut ready: Vec<Candidate> = Vec::new();
    let mut cooling: Vec<Candidate> = Vec::new();

    for c in candidates.drain(..) {
        let rt = store.runtime_state(&c.account.id);
        let cd = rt.cooldown_until.max(c.account.cooldown_until);
        if cd > now {
            cooling.push(c);
        } else {
            ready.push(c);
        }
    }

    ready.sort_by_key(|c| {
        let rt = store.runtime_state(&c.account.id);
        let lat = if rt.ewma_latency_ms > 0 {
            rt.ewma_latency_ms
        } else if c.account.ewma_latency_ms > 0 {
            c.account.ewma_latency_ms
        } else {
            3500
        };
        let fails = rt.consecutive_failures.max(c.account.consecutive_failures);
        let cn_rank = if strategy == "cn_first" && !c.account.cn_direct {
            1
        } else {
            0
        };
        let lat_rank = if strategy == "lowest_latency" { lat } else { lat / 1500 };
        (cn_rank, rt.in_flight, fails, lat_rank, -c.account.priority)
    });

    if ready.len() > 1 && matches!(strategy, "priority_round_robin" | "daily_quota_first") {
        let shift = (store.rr_counter.fetch_add(1, Ordering::Relaxed) as usize) % ready.len();
        ready.rotate_left(shift);
    }

    candidates.extend(ready);
    candidates.extend(cooling);
}

pub fn list_models_payload(store: &PoolStore) -> Value {
    let (accounts, _) = store.snapshot();
    let ts = now_unix_f64() as i64;
    let mut seen: HashSet<String> = HashSet::new();
    let mut data: Vec<Value> = Vec::new();

    for (id, desc) in [
        ("auto:free", "Pure free smart routing (strictly $0, auto failover)"),
        ("auto:strong", "Flagship S/A-tier free models only"),
        ("auto:daily-free", "Daily-resetting free quotas first"),
        ("auto:agent", "Tool-calling & long-context free pool"),
        ("auto:cn-free", "China direct low-latency free pool"),
        ("auto:global-free", "Global free LLM pool"),
    ] {
        seen.insert(id.to_string());
        data.push(json!({
            "id": id,
            "object": "model",
            "created": ts,
            "owned_by": "tokenspring",
            "description": desc,
        }));
    }

    for a in accounts {
        if !a.enabled {
            continue;
        }
        let acc_id = format!("account:{}", a.id);
        if seen.insert(acc_id.clone()) {
            data.push(json!({
                "id": acc_id,
                "object": "model",
                "created": ts,
                "owned_by": a.provider_id,
            }));
        }
        for m in a.models {
            if seen.insert(m.clone()) {
                data.push(json!({
                    "id": m,
                    "object": "model",
                    "created": ts,
                    "owned_by": a.provider_id,
                }));
            }
            let scoped = format!("{}::{}", a.provider_id, m);
            if seen.insert(scoped.clone()) {
                data.push(json!({
                    "id": scoped,
                    "object": "model",
                    "created": ts,
                    "owned_by": a.provider_id,
                }));
            }
        }
    }

    json!({
        "object": "list",
        "data": data,
    })
}

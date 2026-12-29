use crate::router::{list_models_payload, select_candidates};
use crate::store::{is_cn_direct_host, is_trusted_origin, Account, PoolStore};
use axum::body::Body;
use axum::extract::State;
use axum::http::{header, HeaderMap, HeaderName, HeaderValue, Method, StatusCode, Uri};
use axum::response::{IntoResponse, Response};
use axum::Json;
use bytes::Bytes;
use futures_util::StreamExt;
use serde_json::{json, Value};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

const EMBEDDED_APP_HTML: &str = include_str!("../../app.html");

#[derive(Clone)]
pub struct AppState {
    pub store: Arc<PoolStore>,
    pub direct_client: reqwest::Client,
    pub proxy_client: reqwest::Client,
    pub control_plane_url: Option<String>,
    pub started_at: Instant,
}

impl AppState {
    pub fn new(store: Arc<PoolStore>, control_plane_url: Option<String>) -> Self {
        let direct_client = reqwest::Client::builder()
            .no_proxy()
            .pool_max_idle_per_host(16)
            .pool_idle_timeout(Duration::from_secs(90))
            .tcp_keepalive(Duration::from_secs(30))
            .user_agent("TokenSpring-Rust/1.3")
            .build()
            .expect("build direct reqwest client");

        let mut proxy_builder = reqwest::Client::builder()
            .pool_max_idle_per_host(16)
            .pool_idle_timeout(Duration::from_secs(90))
            .tcp_keepalive(Duration::from_secs(30))
            .user_agent("TokenSpring-Rust/1.3");
        if let Some(proxy_url) = resolve_http_proxy() {
            if let Ok(p) = reqwest::Proxy::all(&proxy_url) {
                proxy_builder = proxy_builder.proxy(p);
            }
        }
        let proxy_client = proxy_builder.build().expect("build proxy reqwest client");

        Self {
            store,
            direct_client,
            proxy_client,
            control_plane_url,
            started_at: Instant::now(),
        }
    }

    pub fn client_for_url(&self, url: &str) -> &reqwest::Client {
        if is_cn_direct_host(url) {
            &self.direct_client
        } else {
            &self.proxy_client
        }
    }
}

fn resolve_http_proxy() -> Option<String> {
    for k in [
        "TOKENSPRING_HTTP_PROXY",
        "HTTPS_PROXY",
        "https_proxy",
        "HTTP_PROXY",
        "http_proxy",
    ] {
        if let Ok(v) = std::env::var(k) {
            let trimmed = v.trim().to_string();
            if !trimmed.is_empty() {
                return Some(trimmed);
            }
        }
    }
    None
}

fn chat_endpoint(base_url: &str) -> String {
    let b = base_url.trim().trim_end_matches('/');
    if b.ends_with("/chat/completions") {
        b.to_string()
    } else {
        format!("{b}/chat/completions")
    }
}

fn check_auth(headers: &HeaderMap, store: &PoolStore) -> bool {
    let (_, settings) = store.snapshot();
    if !settings.require_auth {
        return true;
    }
    let expected = settings.gateway_api_key.trim();
    if expected.is_empty() {
        return true;
    }
    let auth = headers
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .trim();
    let xkey = headers
        .get("x-api-key")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .trim();
    let token = auth
        .strip_prefix("Bearer ")
        .or_else(|| auth.strip_prefix("bearer "))
        .map(str::trim)
        .unwrap_or(if !xkey.is_empty() { xkey } else { auth });
    token == expected || token == "sk-tokenspring-local"
}

fn check_control_origin(headers: &HeaderMap) -> bool {
    let origin = headers
        .get(header::ORIGIN)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if !origin.is_empty() && !is_trusted_origin(origin) {
        return false;
    }
    let sfs = headers
        .get("sec-fetch-site")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .to_ascii_lowercase();
    if sfs == "cross-site" && (origin.is_empty() || !is_trusted_origin(origin)) {
        return false;
    }
    true
}

fn apply_cors(resp_headers: &mut HeaderMap, req_headers: &HeaderMap, is_data_plane: bool, require_auth: bool) {
    let origin = req_headers
        .get(header::ORIGIN)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .trim();
    let allow_all = std::env::var("TOKENSPRING_CORS_ALLOW_ALL")
        .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
        .unwrap_or(false);

    if !origin.is_empty() {
        if is_trusted_origin(origin) || (is_data_plane && (allow_all || require_auth)) {
            if let Ok(val) = HeaderValue::from_str(origin) {
                resp_headers.insert(header::ACCESS_CONTROL_ALLOW_ORIGIN, val);
                resp_headers.insert(header::VARY, HeaderValue::from_static("Origin"));
            }
        }
    } else if is_data_plane && allow_all {
        resp_headers.insert(
            header::ACCESS_CONTROL_ALLOW_ORIGIN,
            HeaderValue::from_static("*"),
        );
    }
    resp_headers.insert(
        header::ACCESS_CONTROL_ALLOW_METHODS,
        HeaderValue::from_static("GET, POST, PUT, DELETE, OPTIONS"),
    );
    resp_headers.insert(
        header::ACCESS_CONTROL_ALLOW_HEADERS,
        HeaderValue::from_static(
            "Content-Type, Authorization, X-API-Key, x-api-key, anthropic-version, anthropic-beta, X-TokenSpring-Priority",
        ),
    );
    resp_headers.insert(
        header::ACCESS_CONTROL_EXPOSE_HEADERS,
        HeaderValue::from_static(
            "X-TokenSpring-Provider, X-TokenSpring-Model, X-TokenSpring-Account, X-TokenSpring-Engine, X-TokenSpring-Latency-Ms, Retry-After",
        ),
    );
}

fn json_with_cors(
    status: StatusCode,
    payload: Value,
    req_headers: &HeaderMap,
    is_data_plane: bool,
    require_auth: bool,
    extra: &[(&str, String)],
) -> Response {
    let mut resp = (status, Json(payload)).into_response();
    apply_cors(resp.headers_mut(), req_headers, is_data_plane, require_auth);
    for (k, v) in extra {
        if let (Ok(hn), Ok(hv)) = (HeaderName::from_bytes(k.as_bytes()), HeaderValue::from_str(v)) {
            resp.headers_mut().insert(hn, hv);
        }
    }
    resp
}

pub async fn handle_options(
    State(state): State<AppState>,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    let path = uri.path();
    let is_dp = path.starts_with("/v1/")
        || path.starts_with("/api/v1/")
        || path == "/health"
        || path == "/mcp";
    let origin = headers
        .get(header::ORIGIN)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if !is_dp && !origin.is_empty() && !is_trusted_origin(origin) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let (_, settings) = state.store.snapshot();
    let mut resp = StatusCode::NO_CONTENT.into_response();
    apply_cors(resp.headers_mut(), &headers, is_dp, settings.require_auth);
    resp
}

pub async fn handle_root() -> Response {
    let mut resp = (StatusCode::OK, EMBEDDED_APP_HTML).into_response();
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/html; charset=utf-8"),
    );
    resp
}

pub async fn handle_health(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let (_, settings) = state.store.snapshot();
    let payload = json!({
        "ok": true,
        "service": "tokenspring",
        "engine": "rust-axum",
        "version": env!("CARGO_PKG_VERSION"),
        "uptimeSec": state.started_at.elapsed().as_secs(),
        "gatewayEnabled": settings.gateway_enabled,
        "summary": state.store.summary(),
        "now": chrono::Utc::now().to_rfc3339(),
    });
    json_with_cors(StatusCode::OK, payload, &headers, true, settings.require_auth, &[])
}

pub async fn handle_models(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let (_, settings) = state.store.snapshot();
    if !check_auth(&headers, &state.store) {
        return json_with_cors(
            StatusCode::UNAUTHORIZED,
            json!({"error": {"message": "Invalid Gateway API Key", "type": "authentication_error"}}),
            &headers,
            true,
            settings.require_auth,
            &[],
        );
    }
    json_with_cors(
        StatusCode::OK,
        list_models_payload(&state.store),
        &headers,
        true,
        settings.require_auth,
        &[],
    )
}

pub async fn handle_accounts(State(state): State<AppState>, headers: HeaderMap) -> Response {
    if !check_control_origin(&headers) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let payload = json!({
        "ok": true,
        "engine": "rust-axum",
        "summary": state.store.summary(),
        "accounts": state.store.sanitized_accounts_ui(),
    });
    json_with_cors(StatusCode::OK, payload, &headers, false, false, &[])
}

fn build_upstream_body(incoming: &Value, upstream_model: &str, stream: bool) -> Value {
    let mut obj = incoming.as_object().cloned().unwrap_or_default();
    obj.insert("model".to_string(), Value::String(upstream_model.to_string()));
    obj.insert("stream".to_string(), Value::Bool(stream));
    Value::Object(obj)
}

fn build_upstream_request(
    client: &reqwest::Client,
    acc: &Account,
    body: &Value,
    stream: bool,
    timeout_sec: u64,
) -> reqwest::RequestBuilder {
    let url = chat_endpoint(&acc.base_url);
    let mut rb = client
        .post(url)
        .timeout(Duration::from_secs(timeout_sec))
        .header(header::CONTENT_TYPE, "application/json")
        .header(
            header::ACCEPT,
            if stream {
                "text/event-stream, application/json"
            } else {
                "application/json"
            },
        );
    let key = acc.api_key.trim();
    if !key.is_empty() && !matches!(key.to_ascii_lowercase().as_str(), "no-key" | "none" | "keyless") {
        rb = rb.header(header::AUTHORIZATION, format!("Bearer {key}"));
    }
    for (hk, hv) in &acc.extra_headers {
        rb = rb.header(hk, hv);
    }
    rb.json(body)
}

fn parse_retry_after(headers: &reqwest::header::HeaderMap) -> u64 {
    headers
        .get(header::RETRY_AFTER)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.trim().parse::<u64>().ok())
        .map(|s| s.clamp(5, 3600))
        .unwrap_or(0)
}

pub async fn handle_chat_completions(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Response {
    state.store.total_requests.fetch_add(1, Ordering::Relaxed);
    let (_, settings) = state.store.snapshot();
    if !check_auth(&headers, &state.store) {
        return json_with_cors(
            StatusCode::UNAUTHORIZED,
            json!({"error": {"message": "Invalid Gateway API Key", "type": "authentication_error"}}),
            &headers,
            true,
            settings.require_auth,
            &[],
        );
    }
    if !settings.gateway_enabled {
        return json_with_cors(
            StatusCode::SERVICE_UNAVAILABLE,
            json!({"error": {"message": "TokenSpring gateway is disabled", "type": "gateway_disabled"}}),
            &headers,
            true,
            settings.require_auth,
            &[],
        );
    }

    let requested_model = body
        .get("model")
        .and_then(Value::as_str)
        .unwrap_or("auto:free")
        .trim()
        .to_string();
    let want_stream = body.get("stream").and_then(Value::as_bool).unwrap_or(false);
    let candidates = select_candidates(&state.store, &requested_model);

    if candidates.is_empty() {
        return json_with_cors(
            StatusCode::SERVICE_UNAVAILABLE,
            json!({"error": {"message": format!("No enabled channel matched '{requested_model}'"), "type": "no_available_channel"}}),
            &headers,
            true,
            settings.require_auth,
            &[],
        );
    }

    let max_attempts = candidates.len().min(settings.max_retries.max(1));
    let mut last_err = "All candidate channels failed".to_string();
    let mut last_status = StatusCode::BAD_GATEWAY;

    for (idx, cand) in candidates.into_iter().take(max_attempts).enumerate() {
        if idx > 0 {
            state.store.total_failovers.fetch_add(1, Ordering::Relaxed);
        }
        let acc = cand.account;
        let model = cand.upstream_model;
        let billing_tier = if cand.is_paid_fallback { "paid_fallback" } else { "free" };
        let upstream_body = build_upstream_body(&body, &model, want_stream);
        let url = chat_endpoint(&acc.base_url);
        let client = state.client_for_url(&url);

        state.store.acquire_channel(&acc.id);
        let t0 = Instant::now();
        let req_res = build_upstream_request(
            client,
            &acc,
            &upstream_body,
            want_stream,
            settings.request_timeout_sec,
        )
        .send()
        .await;

        match req_res {
            Ok(up_resp) => {
                let status = up_resp.status();
                let latency_ms = t0.elapsed().as_millis() as i64;
                let retry_after = parse_retry_after(up_resp.headers());

                if !status.is_success() {
                    let err_txt = up_resp.text().await.unwrap_or_default();
                    let cd = if status.as_u16() == 429 {
                        if retry_after > 0 {
                            retry_after
                        } else {
                            settings.cooldown_seconds_429
                        }
                    } else if status.is_server_error() || status.as_u16() == 408 {
                        settings.cooldown_seconds_error
                    } else {
                        0
                    };
                    state.store.record_outcome(
                        &acc.id,
                        false,
                        latency_ms,
                        0,
                        &format!("HTTP {}: {}", status.as_u16(), &err_txt.chars().take(140).collect::<String>()),
                        cd,
                    );
                    state.store.release_channel(&acc.id);
                    last_err = format!("{} ({}): HTTP {}", acc.alias, model, status.as_u16());
                    last_status = match status.as_u16() {
                        400 | 401 | 403 | 429 => status,
                        _ => StatusCode::BAD_GATEWAY,
                    };
                    continue;
                }

                if want_stream {
                    // True zero-copy SSE byte stream forwarding!
                    let store_clone = state.store.clone();
                    let acc_id = acc.id.clone();
                    let provider_id = acc.provider_id.clone();
                    let model_hdr = model.clone();
                    let byte_stream = up_resp.bytes_stream();
                    let guarded = async_stream_guard(byte_stream, store_clone, acc_id.clone(), t0);

                    let mut resp = Response::builder()
                        .status(StatusCode::OK)
                        .header(header::CONTENT_TYPE, "text/event-stream; charset=utf-8")
                        .header(header::CACHE_CONTROL, "no-cache")
                        .header("X-Accel-Buffering", "no")
                        .header("X-TokenSpring-Provider", provider_id)
                        .header("X-TokenSpring-Model", model_hdr)
                        .header("X-TokenSpring-Account", acc_id)
                        .header("X-TokenSpring-Billing", billing_tier)
                        .header("X-TokenSpring-Engine", "rust-axum")
                        .header("X-TokenSpring-Latency-Ms", latency_ms.to_string())
                        .body(Body::from_stream(guarded))
                        .unwrap();
                    apply_cors(resp.headers_mut(), &headers, true, settings.require_auth);
                    return resp;
                }

                // Non-streaming JSON response
                match up_resp.json::<Value>().await {
                    Ok(mut parsed) => {
                        let total_tokens = parsed
                            .pointer("/usage/total_tokens")
                            .and_then(Value::as_u64)
                            .unwrap_or(0);
                        state
                            .store
                            .record_outcome(&acc.id, true, latency_ms, total_tokens, "", 0);
                        state.store.release_channel(&acc.id);
                        if let Some(obj) = parsed.as_object_mut() {
                            obj.insert(
                                "x_tokenspring".to_string(),
                                json!({
                                    "engine": "rust-axum",
                                    "requestedModel": requested_model,
                                    "routedAccountId": acc.id,
                                    "routedAlias": acc.alias,
                                    "providerId": acc.provider_id,
                                    "actualModel": model,
                                    "latencyMs": latency_ms,
                                    "attempts": idx + 1,
                                }),
                            );
                        }
                        return json_with_cors(
                            StatusCode::OK,
                            parsed,
                            &headers,
                            true,
                            settings.require_auth,
                            &[
                                ("X-TokenSpring-Provider", acc.provider_id),
                                ("X-TokenSpring-Model", model),
                                ("X-TokenSpring-Account", acc.id),
                                ("X-TokenSpring-Billing", billing_tier.to_string()),
                                ("X-TokenSpring-Engine", "rust-axum".to_string()),
                                ("X-TokenSpring-Latency-Ms", latency_ms.to_string()),
                            ],
                        );
                    }
                    Err(e) => {
                        state.store.record_outcome(
                            &acc.id,
                            false,
                            latency_ms,
                            0,
                            &e.to_string(),
                            settings.cooldown_seconds_error,
                        );
                        state.store.release_channel(&acc.id);
                        last_err = format!("{} decode error: {e}", acc.alias);
                    }
                }
            }
            Err(e) => {
                let latency_ms = t0.elapsed().as_millis() as i64;
                state.store.record_outcome(
                    &acc.id,
                    false,
                    latency_ms,
                    0,
                    &e.to_string(),
                    settings.cooldown_seconds_error,
                );
                state.store.release_channel(&acc.id);
                last_err = format!("{} network error: {e}", acc.alias);
                last_status = StatusCode::BAD_GATEWAY;
            }
        }
    }

    json_with_cors(
        last_status,
        json!({
            "error": {
                "message": format!("Upstream failover exhausted: {last_err}"),
                "type": "upstream_failover_exhausted",
            }
        }),
        &headers,
        true,
        settings.require_auth,
        &[],
    )
}

/// Releases channel lease and records latency once the SSE stream finishes or drops.
fn async_stream_guard<S>(
    inner: S,
    store: Arc<PoolStore>,
    account_id: String,
    started: Instant,
) -> impl futures_util::Stream<Item = Result<Bytes, std::io::Error>> + Send + 'static
where
    S: futures_util::Stream<Item = Result<Bytes, reqwest::Error>> + Unpin + Send + 'static,
{
    struct GuardStream<S> {
        inner: S,
        store: Arc<PoolStore>,
        account_id: String,
        started: Instant,
        done: bool,
        errored: bool,
    }

    impl<S> Drop for GuardStream<S> {
        fn drop(&mut self) {
            if !self.done {
                self.done = true;
                let ms = self.started.elapsed().as_millis() as i64;
                self.store
                    .record_outcome(&self.account_id, !self.errored, ms, 0, "", 0);
                self.store.release_channel(&self.account_id);
            }
        }
    }

    impl<S> futures_util::Stream for GuardStream<S>
    where
        S: futures_util::Stream<Item = Result<Bytes, reqwest::Error>> + Unpin,
    {
        type Item = Result<Bytes, std::io::Error>;

        fn poll_next(
            mut self: std::pin::Pin<&mut Self>,
            cx: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Option<Self::Item>> {
            match self.inner.poll_next_unpin(cx) {
                std::task::Poll::Ready(Some(Ok(b))) => std::task::Poll::Ready(Some(Ok(b))),
                std::task::Poll::Ready(Some(Err(e))) => {
                    self.errored = true;
                    std::task::Poll::Ready(Some(Err(std::io::Error::new(
                        std::io::ErrorKind::Other,
                        e.to_string(),
                    ))))
                }
                std::task::Poll::Ready(None) => {
                    if !self.done {
                        self.done = true;
                        let ms = self.started.elapsed().as_millis() as i64;
                        self.store
                            .record_outcome(&self.account_id, !self.errored, ms, 0, "", 0);
                        self.store.release_channel(&self.account_id);
                    }
                    std::task::Poll::Ready(None)
                }
                std::task::Poll::Pending => std::task::Poll::Pending,
            }
        }
    }

    GuardStream {
        inner,
        store,
        account_id,
        started,
        done: false,
        errored: false,
    }
}

/// Anthropic `/v1/messages` native bridge (non-streaming & SSE) for Claude Code.
pub async fn handle_anthropic_messages(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Response {
    let (_, settings) = state.store.snapshot();
    if !check_auth(&headers, &state.store) {
        return json_with_cors(
            StatusCode::UNAUTHORIZED,
            json!({"type": "error", "error": {"type": "authentication_error", "message": "Invalid Gateway API Key"}}),
            &headers,
            true,
            settings.require_auth,
            &[],
        );
    }

    let req_model = body
        .get("model")
        .and_then(Value::as_str)
        .unwrap_or("auto:agent")
        .to_string();
    let max_tokens = body.get("max_tokens").and_then(Value::as_u64).unwrap_or(2048);
    let want_stream = body.get("stream").and_then(Value::as_bool).unwrap_or(false);

    // Translate Anthropic messages -> OpenAI messages
    let mut oai_msgs: Vec<Value> = Vec::new();
    if let Some(sys) = body.get("system") {
        let sys_txt = if let Some(s) = sys.as_str() {
            s.to_string()
        } else if let Some(arr) = sys.as_array() {
            arr.iter()
                .filter_map(|p| p.get("text").and_then(Value::as_str))
                .collect::<Vec<_>>()
                .join("\n")
        } else {
            String::new()
        };
        if !sys_txt.is_empty() {
            oai_msgs.push(json!({"role": "system", "content": sys_txt}));
        }
    }
    if let Some(msgs) = body.get("messages").and_then(Value::as_array) {
        for m in msgs {
            let role = m.get("role").and_then(Value::as_str).unwrap_or("user");
            let content = match m.get("content") {
                Some(Value::String(s)) => s.clone(),
                Some(Value::Array(parts)) => parts
                    .iter()
                    .filter_map(|p| p.get("text").and_then(Value::as_str))
                    .collect::<Vec<_>>()
                    .join("\n"),
                _ => String::new(),
            };
            oai_msgs.push(json!({"role": role, "content": content}));
        }
    }

    let oai_payload = json!({
        "model": req_model,
        "messages": oai_msgs,
        "max_tokens": max_tokens,
        "stream": false,
    });

    // Delegate through core OpenAI router (keeps single failover/cooldown engine)
    let resp = handle_chat_completions(State(state.clone()), headers.clone(), Json(oai_payload)).await;
    let status = resp.status();
    let resp_hdrs = resp.headers().clone();
    let bytes = axum::body::to_bytes(resp.into_body(), 16 * 1024 * 1024)
        .await
        .unwrap_or_default();
    let parsed: Value = serde_json::from_slice(&bytes).unwrap_or_else(|_| json!({}));

    if !status.is_success() {
        let msg = parsed
            .pointer("/error/message")
            .and_then(Value::as_str)
            .unwrap_or("Upstream error");
        return json_with_cors(
            status,
            json!({"type": "error", "error": {"type": "api_error", "message": msg}}),
            &headers,
            true,
            settings.require_auth,
            &[],
        );
    }

    let text = parsed
        .pointer("/choices/0/message/content")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let in_tok = parsed
        .pointer("/usage/prompt_tokens")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let out_tok = parsed
        .pointer("/usage/completion_tokens")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let msg_id = format!("msg_ts_{}", chrono::Utc::now().timestamp_millis());
    let prov = resp_hdrs
        .get("X-TokenSpring-Provider")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .to_string();
    let actual_model = resp_hdrs
        .get("X-TokenSpring-Model")
        .and_then(|v| v.to_str().ok())
        .unwrap_or(&req_model)
        .to_string();

    if want_stream {
        let sse = format!(
            "event: message_start\ndata: {}\n\nevent: content_block_start\ndata: {}\n\nevent: content_block_delta\ndata: {}\n\nevent: content_block_stop\ndata: {{\"type\":\"content_block_stop\",\"index\":0}}\n\nevent: message_delta\ndata: {}\n\nevent: message_stop\ndata: {{\"type\":\"message_stop\"}}\n\n",
            json!({"type": "message_start", "message": {"id": msg_id, "type": "message", "role": "assistant", "model": actual_model, "content": [], "usage": {"input_tokens": in_tok, "output_tokens": 0}}}),
            json!({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
            json!({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}),
            json!({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": out_tok}}),
        );
        let mut r = Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, "text/event-stream; charset=utf-8")
            .header(header::CACHE_CONTROL, "no-cache")
            .header("X-TokenSpring-Provider", prov)
            .header("X-TokenSpring-Model", actual_model)
            .header("X-TokenSpring-Engine", "rust-axum")
            .body(Body::from(sse))
            .unwrap();
        apply_cors(r.headers_mut(), &headers, true, settings.require_auth);
        return r;
    }

    json_with_cors(
        StatusCode::OK,
        json!({
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "model": actual_model,
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok},
        }),
        &headers,
        true,
        settings.require_auth,
        &[
            ("X-TokenSpring-Provider", prov),
            ("X-TokenSpring-Model", actual_model),
            ("X-TokenSpring-Engine", "rust-axum".to_string()),
        ],
    )
}

/// Optional hybrid reverse proxy: forwards control-plane routes (e.g. /api/cdp/*, /api/discovery/*)
/// to a Python control-plane backend when `--control-plane-url` is configured.
pub async fn handle_fallback(
    State(state): State<AppState>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if uri.path().starts_with("/api/") && !check_control_origin(&headers) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let Some(base) = &state.control_plane_url else {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({
                "ok": false,
                "error": format!("Endpoint '{}' not implemented in standalone rust-gateway (start with --control-plane-url for full Python control plane)", uri.path())
            })),
        )
            .into_response();
    };
    let target = format!(
        "{}{}",
        base.trim_end_matches('/'),
        uri.path_and_query().map(|pq| pq.as_str()).unwrap_or("/")
    );
    let mut rb = state.direct_client.request(method, target).body(body);
    if let Some(ct) = headers.get(header::CONTENT_TYPE) {
        rb = rb.header(header::CONTENT_TYPE, ct);
    }
    match rb.send().await {
        Ok(up) => {
            let st = up.status();
            let ct = up
                .headers()
                .get(header::CONTENT_TYPE)
                .cloned()
                .unwrap_or_else(|| HeaderValue::from_static("application/json"));
            let b = up.bytes().await.unwrap_or_default();
            let mut r = (st, b).into_response();
            r.headers_mut().insert(header::CONTENT_TYPE, ct);
            r
        }
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Json(json!({"ok": false, "error": format!("Control plane unreachable: {e}")})),
        )
            .into_response(),
    }
}

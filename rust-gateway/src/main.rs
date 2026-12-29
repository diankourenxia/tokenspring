mod proxy;
mod router;
mod store;

use axum::routing::{get, options, post};
use axum::Router;
use clap::Parser;
use proxy::AppState;
use std::net::SocketAddr;
use std::path::PathBuf;
use store::PoolStore;

#[derive(Parser, Debug)]
#[command(
    name = "tokenspring-gateway",
    about = "TokenSpring Rust single-binary data-plane gateway (OpenAI + Anthropic + HTTP/2 pool)"
)]
struct Args {
    #[arg(long, default_value = "127.0.0.1", env = "TOKENSPRING_HOST")]
    host: String,

    #[arg(long, default_value_t = 8789, env = "TOKENSPRING_PORT")]
    port: u16,

    #[arg(long, default_value = "../data", env = "TOKENSPRING_DATA_DIR")]
    data_dir: PathBuf,

    /// Optional Python control-plane URL (e.g. http://127.0.0.1:8790) for hybrid /api/cdp/* & discovery proxying
    #[arg(long, env = "TOKENSPRING_CONTROL_PLANE_URL")]
    control_plane_url: Option<String>,
}

pub fn build_app(state: AppState) -> Router {
    Router::new()
        .route("/", get(proxy::handle_root))
        .route("/index.html", get(proxy::handle_root))
        .route("/app.html", get(proxy::handle_root))
        .route("/health", get(proxy::handle_health))
        .route("/v1/models", get(proxy::handle_models))
        .route("/api/v1/models", get(proxy::handle_models))
        .route("/v1/chat/completions", post(proxy::handle_chat_completions))
        .route("/api/v1/chat/completions", post(proxy::handle_chat_completions))
        .route("/v1/messages", post(proxy::handle_anthropic_messages))
        .route("/api/v1/messages", post(proxy::handle_anthropic_messages))
        .route("/api/accounts", get(proxy::handle_accounts))
        .route("/{*path}", options(proxy::handle_options))
        .fallback(proxy::handle_fallback)
        .with_state(state)
}

#[tokio::main]
async fn main() {
    let args = Args::parse();
    let store = PoolStore::new(args.data_dir.clone());
    let summary = store.summary();
    let state = AppState::new(store, args.control_plane_url.clone());
    let app = build_app(state);

    let addr: SocketAddr = format!("{}:{}", args.host, args.port)
        .parse()
        .expect("valid host:port");

    println!(
        "[tokenspring-rust] v{} listening on http://{}/ (OpenAI: /v1, Anthropic: /v1/messages, inPool={})",
        env!("CARGO_PKG_VERSION"),
        addr,
        summary["inPoolAccounts"]
    );

    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .expect("bind TCP listener");
    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await
        .expect("run axum server");
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::router::{resolve_model_alias, select_candidates};
    use crate::store::{is_trusted_origin, Account, Settings};
    use axum::http::StatusCode;
    use axum::Json;
    use serde_json::{json, Value};
    use std::collections::HashMap;

    fn make_acc(id: &str, pid: &str, base_url: &str, model: &str, prio: i64) -> Account {
        Account {
            id: id.to_string(),
            provider_id: pid.to_string(),
            provider_name: pid.to_string(),
            alias: format!("{pid} #{id}"),
            region: "cn".to_string(),
            cn_direct: true,
            base_url: base_url.to_string(),
            api_key: "sk-secret-never-leak-9999".to_string(),
            default_model: model.to_string(),
            models: vec![model.to_string()],
            exhausted_models: HashMap::new(),
            daily_limit: 500,
            rpm_limit: 30,
            priority: prio,
            enabled: true,
            in_pool: true,
            paid_fallback_allowed: false,
            extra_headers: HashMap::new(),
            capabilities: vec!["chat".to_string(), "tools".to_string(), "agent".to_string()],
            used_today: 0,
            total_calls: 0,
            total_success: 0,
            total_tokens: 0,
            last_latency_ms: 120,
            ewma_latency_ms: 120,
            last_status: "healthy".to_string(),
            consecutive_failures: 0,
            cooldown_until: 0.0,
        }
    }

    #[test]
    fn origin_guard_blocks_untrusted_sites_and_allows_local_and_extensions() {
        assert!(is_trusted_origin(""));
        assert!(is_trusted_origin("http://127.0.0.1:8789"));
        assert!(is_trusted_origin("http://localhost:3000"));
        assert!(is_trusted_origin("chrome-extension://abcdefghijklmnop"));
        assert!(is_trusted_origin("tauri://localhost"));
        assert!(!is_trusted_origin("https://evil.example.com"));
        assert!(!is_trusted_origin("http://127.0.0.1.evil.com"));
    }

    #[test]
    fn auto_free_strictly_excludes_paid_only_providers_and_resolves_aliases() {
        let accs = vec![
            make_acc("a1", "deepseek", "http://127.0.0.1:1/v1", "deepseek-chat", 99),
            make_acc("a2", "ollama-cloud", "http://127.0.0.1:1/v1", "qwen3", 99),
            make_acc("a3", "modelscope", "http://127.0.0.1:1/v1", "Qwen/Qwen4-35B-A3B", 80),
        ];
        let settings = Settings::default();
        assert_eq!(resolve_model_alias("claude-sonnet-4", &accs, &settings), "auto:agent");

        let store = PoolStore::from_in_memory(accs, settings);
        let cands = select_candidates(&store, "auto:free");
        assert_eq!(cands.len(), 1);
        assert_eq!(cands[0].account.provider_id, "modelscope");

        // Sanitized UI view must never expose plaintext key
        let ui = serde_json::to_string(&store.sanitized_accounts_ui()).unwrap();
        assert!(!ui.contains("sk-secret-never-leak-9999"));
    }

    #[tokio::test]
    async fn end_to_end_failover_and_sse_streaming_and_csrf_block() {
        // 1. Spawn mock upstream: /bad/v1/chat/completions -> 429, /good/v1/chat/completions -> 200 JSON or SSE
        let mock_upstream = Router::new()
            .route(
                "/bad/v1/chat/completions",
                post(|| async { (StatusCode::TOO_MANY_REQUESTS, Json(json!({"error": {"message": "rate limited"}}))) }),
            )
            .route(
                "/good/v1/chat/completions",
                post(|Json(body): Json<Value>| async move {
                    if body.get("stream").and_then(Value::as_bool).unwrap_or(false) {
                        let sse = "data: {\"id\":\"c1\",\"choices\":[{\"delta\":{\"content\":\"hi-rust\"}}]}\n\ndata: [DONE]\n\n";
                        axum::response::Response::builder()
                            .status(StatusCode::OK)
                            .header("content-type", "text/event-stream")
                            .body(axum::body::Body::from(sse))
                            .unwrap()
                    } else {
                        axum::response::IntoResponse::into_response((
                            StatusCode::OK,
                            Json(json!({
                                "id": "chatcmpl-rust-ok",
                                "object": "chat.completion",
                                "choices": [{"index": 0, "message": {"role": "assistant", "content": "pong-from-rust"}, "finish_reason": "stop"}],
                                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
                            })),
                        ))
                    }
                }),
            );

        let up_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let up_addr = up_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(up_listener, mock_upstream).await.unwrap();
        });

        let mut settings = Settings::default();
        settings.strategy = "lowest_latency".to_string();
        let accs = vec![
            make_acc("bad1", "groq", &format!("http://{up_addr}/bad/v1"), "llama-3.3-70b", 95),
            make_acc("good1", "modelscope", &format!("http://{up_addr}/good/v1"), "Qwen/Qwen4-35B-A3B", 80),
        ];
        let store = PoolStore::from_in_memory(accs, settings);
        let app = build_app(AppState::new(store, None));

        let gw_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let gw_addr = gw_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(gw_listener, app).await.unwrap();
        });

        let client = reqwest::Client::builder().no_proxy().build().unwrap();

        // A. Non-streaming failover (429 on bad1 -> 200 on good1)
        let r1 = client
            .post(format!("http://{gw_addr}/v1/chat/completions"))
            .json(&json!({"model": "auto:free", "messages": [{"role": "user", "content": "ping"}]}))
            .send()
            .await
            .unwrap();
        assert_eq!(r1.status(), StatusCode::OK);
        assert_eq!(r1.headers().get("X-TokenSpring-Provider").unwrap(), "modelscope");
        assert_eq!(r1.headers().get("X-TokenSpring-Engine").unwrap(), "rust-axum");
        let j1: Value = r1.json().await.unwrap();
        assert_eq!(j1["choices"][0]["message"]["content"], "pong-from-rust");

        // B. True SSE streaming
        let r2 = client
            .post(format!("http://{gw_addr}/v1/chat/completions"))
            .json(&json!({"model": "auto:free", "stream": true, "messages": [{"role": "user", "content": "ping"}]}))
            .send()
            .await
            .unwrap();
        assert_eq!(r2.status(), StatusCode::OK);
        let txt = r2.text().await.unwrap();
        assert!(txt.contains("hi-rust"));
        assert!(txt.contains("[DONE]"));

        // C. Anthropic /v1/messages bridge
        let r3 = client
            .post(format!("http://{gw_addr}/v1/messages"))
            .json(&json!({"model": "claude-sonnet-4", "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}]}))
            .send()
            .await
            .unwrap();
        assert_eq!(r3.status(), StatusCode::OK);
        let j3: Value = r3.json().await.unwrap();
        assert_eq!(j3["content"][0]["text"], "pong-from-rust");

        // D. Cross-origin guard blocks evil origin on /api/accounts
        let r4 = client
            .get(format!("http://{gw_addr}/api/accounts"))
            .header("Origin", "https://evil.example.com")
            .send()
            .await
            .unwrap();
        assert_eq!(r4.status(), StatusCode::FORBIDDEN);
    }
}

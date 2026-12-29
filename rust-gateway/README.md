# TokenSpring Rust Gateway (`tokenspring-gateway`)

High-performance, single-binary Rust data-plane gateway for **TokenSpring** built with **Axum + Tokio + Reqwest (Rustls HTTP/2 connection pool)**.

## Why a Rust Data Plane?

- **Zero runtime dependencies**: single ~6–8 MB native binary for macOS, Linux, and Windows (no Python install, no venv, no OpenSSL dependency thanks to `rustls`).
- **Embedded Web Console**: `app.html` is compiled straight into the binary via `include_str!`.
- **True HTTP/2 + Keep-Alive upstream pooling**: eliminates repeated TCP + TLS handshakes to overseas free LLM endpoints (OpenRouter, Groq, Gemini, NVIDIA NIM, OVHcloud, Kilo Code).
- **Zero-copy SSE streaming & pre-first-byte failover**: validates upstream HTTP `200` before sending headers to the client; `429` / `5xx` fails over seamlessly before the first byte.
- **100% schema-compatible** with TokenSpring's `data/pool.json` and `data/settings.json` (with automatic mtime hot-reload).
- **Same local security guard**: blocks untrusted cross-origin browser requests (`Origin` / `Sec-Fetch-Site: cross-site`) against `/api/*`, and never exposes plaintext API keys.

## Quick Start

```bash
cd rust-gateway
cargo build --release

# Standalone mode (zero Python required)
./target/release/tokenspring-gateway --host 127.0.0.1 --port 8789 --data-dir ../data

# Hybrid mode: Rust handles 100% of /v1/* traffic, proxies /api/cdp/* & discovery to Python
./target/release/tokenspring-gateway \
  --host 127.0.0.1 --port 8789 \
  --data-dir ../data \
  --control-plane-url http://127.0.0.1:8790
```

## Endpoints Supported Natively

- `GET /` — Embedded TokenSpring Web Console
- `GET /health` — Engine status, uptime, pool summary
- `GET /v1/models` — OpenAI virtual routes (`auto:free`, `auto:agent`, `auto:strong`, etc.) + pool models
- `POST /v1/chat/completions` — OpenAI non-streaming & zero-copy SSE streaming with multi-channel failover
- `POST /v1/messages` — Native Anthropic Messages bridge for Claude Code (`ANTHROPIC_BASE_URL=http://127.0.0.1:8789`)
- `GET /api/accounts` — Sanitized account health view (origin-protected)

## Run Tests & Benchmarks

```bash
# Unit + live local failover/SSE/Anthropic/CSRF tests
cargo test

# Head-to-head benchmark against Python stdlib gateway
cd ..
python3 scripts/benchmark_gateways.py
```

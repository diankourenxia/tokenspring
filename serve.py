#!/usr/bin/env python3
"""
TokenSpring · 算力泉 Server (127.0.0.1:8789)
============================================
Standalone beginner- and AI-first free LLM pooling gateway (/v1/chat/completions,
/v1/models, /llms.txt, /api/agent/manifest), live balance checker, and batch runner.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import mimetypes
import os
import queue
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import agent_quotas
import alerts
import analytics_engine
import anthropic_adapter
import balance_checker
import cdp_claim_engine
import cli_bridge
import daily_review
import discovery_engine
import gateway_engine
import mcp_server
import model_quality
import pool_store
import radar_bridge
import scheduler
import sniffer_engine

_FAVICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none">'
    b'<rect width="32" height="32" rx="9" fill="#0c0c10"/>'
    b'<circle cx="16" cy="21" r="8.5" stroke="#ffd978" stroke-opacity="0.35" stroke-width="1.6"/>'
    b'<circle cx="16" cy="21" r="5" stroke="#ffd978" stroke-opacity="0.72" stroke-width="1.7"/>'
    b'<path d="M16 6.5c2.6 3.7 4.6 6.7 4.6 9.2a4.6 4.6 0 1 1-9.2 0c0-2.5 2-5.5 4.6-9.2z" fill="#ffd978"/>'
    b'<circle cx="16" cy="16.2" r="1.7" fill="#0c0c10"/>'
    b'</svg>'
)


class TokenSpringHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    @staticmethod
    def _is_trusted_browser_origin(origin: str) -> bool:
        raw = str(origin or "").strip()
        if not raw:
            return True
        low = raw.lower().rstrip("/")
        if low.startswith(("chrome-extension://", "moz-extension://", "safari-web-extension://")):
            return True
        if low in ("tauri://localhost", "https://tauri.localhost", "http://tauri.localhost"):
            return True
        extra = (os.environ.get("TOKENSPRING_ALLOWED_ORIGINS") or "").strip()
        if extra:
            allowed_extra = {x.strip().lower().rstrip("/") for x in extra.split(",") if x.strip()}
            if "*" in allowed_extra or low in allowed_extra:
                return True
        try:
            u = urllib.parse.urlparse(low)
            if u.scheme in ("http", "https") and (u.hostname or "") in ("127.0.0.1", "localhost", "::1"):
                return True
        except Exception:
            return False
        return False

    def _is_data_plane_path(self, path: str) -> bool:
        p = urllib.parse.urlparse(path or "/").path
        return p in (
            "/health",
            "/llms.txt",
            "/v1/models",
            "/api/v1/models",
            "/v1/chat/completions",
            "/api/v1/chat/completions",
            "/v1/messages",
            "/api/v1/messages",
            "/mcp",
            "/api/mcp/tools",
        )

    def _cors_headers(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        allow_all = (os.environ.get("TOKENSPRING_CORS_ALLOW_ALL") or "").strip().lower() in ("1", "true", "yes")
        is_dp = self._is_data_plane_path(self.path)
        if origin:
            if self._is_trusted_browser_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            elif is_dp and (allow_all or bool(pool_store.load_settings().get("requireAuth"))):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
        elif is_dp and allow_all:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Key, x-api-key, anthropic-version, anthropic-beta, X-TokenSpring-Priority")
        self.send_header("Access-Control-Expose-Headers", "X-TokenSpring-Provider, X-TokenSpring-Model, X-TokenSpring-Account, X-TokenSpring-Billing, X-TokenSpring-Priority, X-TokenSpring-Queue-Wait-Ms, Retry-After")

    def _check_control_plane_origin(self) -> bool:
        """Block cross-origin browser requests (CSRF / drive-by JS) against local management /api/* routes."""
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._is_trusted_browser_origin(origin):
            return False
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site == "cross-site" and not (origin and self._is_trusted_browser_origin(origin)):
            return False
        return True

    def do_OPTIONS(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._is_data_plane_path(self.path) and not self._is_trusted_browser_origin(origin):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

    def _maybe_gzip(self, raw: bytes, content_type: str) -> tuple[bytes, bool]:
        if len(raw) < 2048:
            return raw, False
        ae = (self.headers.get("Accept-Encoding") or "").lower()
        if "gzip" not in ae:
            return raw, False
        ct = (content_type or "").lower()
        if not any(t in ct for t in ("application/json", "text/", "javascript", "svg")):
            return raw, False
        return gzip.compress(raw, compresslevel=5), True

    def _send_json(self, payload: Any, status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        ctype = "application/json; charset=utf-8"
        body, gz = self._maybe_gzip(raw, ctype)
        try:
            self.send_response(status)
            self._cors_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            for hk, hv in (extra_headers or {}).items():
                safe_val = str(hv or "").encode("ascii", "ignore").decode("ascii").strip()
                if safe_val:
                    self.send_header(str(hk), safe_val)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _send_bytes(self, content: bytes, content_type: str, *, status: int = 200, filename: str | None = None) -> None:
        body, gz = (content, False) if filename else self._maybe_gzip(content, content_type)
        try:
            self.send_response(status)
            self._cors_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _send_file(self, path: Path) -> None:
        if not path.is_file():
            self._send_json({"ok": False, "error": "Not found"}, status=404)
            return
        ctype, _ = mimetypes.guess_type(str(path))
        if not ctype:
            ctype = "text/html; charset=utf-8" if path.suffix == ".html" else "application/octet-stream"
        elif ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        raw = path.read_bytes()
        self._send_bytes(raw, ctype)

    def _read_json(self, max_bytes: int = 2_097_152) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > max_bytes:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON 必须是对象")
        return data

    def _check_gateway_auth(self) -> bool:
        settings = pool_store.load_settings()
        if not settings.get("requireAuth"):
            return True
        expected = str(settings.get("gatewayApiKey") or "").strip()
        if not expected:
            return True
        auth = (self.headers.get("Authorization") or "").strip()
        xkey = (self.headers.get("X-API-Key") or "").strip()
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else (xkey or auth)
        return token in {expected, "sk-tokenspring-local", "sk-free-cockpit-local"}

    def _begin_chunked_sse(self, status: int, content_type: str, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        for hk, hv in (extra_headers or {}).items():
            safe_val = str(hv or "").encode("ascii", "ignore").decode("ascii").strip()
            if safe_val:
                self.send_header(str(hk), safe_val)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    def _write_http_chunk(self, data: bytes) -> None:
        if not data:
            return
        frame = f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"
        self.wfile.write(frame)
        self.wfile.flush()

    def _end_http_chunked(self) -> None:
        try:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_sse_completion(self, resp_json: dict[str, Any]) -> None:
        """Convert a routed completion JSON into standard OpenAI SSE chunks for streaming clients."""
        cid = str(resp_json.get("id") or f"chatcmpl-{uuid.uuid4().hex[:12]}")
        created = int(resp_json.get("created") or time.time())
        model = str(resp_json.get("model") or "auto:free")
        choices = resp_json.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content") or msg.get("reasoning_content") or msg.get("reasoning") or "")

        chunks: list[bytes] = []
        # Role chunk
        c0 = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
        chunks.append(f"data: {json.dumps(c0, ensure_ascii=False)}\n\n".encode("utf-8"))
        # Content chunks (slice smoothly)
        step = 60
        for i in range(0, max(1, len(content)), step):
            piece = content[i : i + step]
            c = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
            chunks.append(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
        # Stop chunk + usage
        c_end = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": resp_json.get("usage"),
            "x_tokenspring": resp_json.get("x_tokenspring") or resp_json.get("x_cockpit"),
            "x_cockpit": resp_json.get("x_cockpit"),
        }
        chunks.append(f"data: {json.dumps(c_end, ensure_ascii=False)}\n\n".encode("utf-8"))
        chunks.append(b"data: [DONE]\n\n")
        body = b"".join(chunks)

        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if p.startswith("/api/") and not self._is_data_plane_path(p) and not self._check_control_plane_origin():
            self._send_json({"ok": False, "error": "Blocked cross-origin request to local TokenSpring control API"}, status=403)
            return

        if p == "/favicon.ico":
            self._send_bytes(_FAVICON_SVG, "image/svg+xml")
            return

        if p == "/health":
            summary = pool_store.compute_pool_summary()
            settings = pool_store.load_settings()
            self._send_json(
                {
                    "ok": True,
                    "service": "tokenspring",
                    "displayName": "算力泉 · TokenSpring",
                    "port": 8789,
                    "gatewayEnabled": bool(settings.get("gatewayEnabled", True)),
                    "gatewayBaseUrl": "http://127.0.0.1:8789/v1",
                    "proxy": gateway_engine.resolve_proxy() or "direct",
                    "summary": summary,
                    "scheduler": scheduler.SCHEDULER.get_snapshot(),
                    "connectionPool": gateway_engine.get_connection_pool_stats(),
                    "now": pool_store.iso_now(),
                }
            )
            return

        if p == "/api/scheduler/status":
            self._send_json({"ok": True, "scheduler": scheduler.SCHEDULER.get_snapshot()})
            return

        # OpenAI-Compatible /v1/models
        if p in ("/v1/models", "/api/v1/models"):
            if not self._check_gateway_auth():
                self._send_json({"error": {"message": "Invalid Gateway API Key", "type": "authentication_error"}}, status=401)
                return
            self._send_json(gateway_engine.list_gateway_models())
            return

        if p == "/llms.txt":
            self._send_bytes(balance_checker.render_llms_txt().encode("utf-8"), "text/plain; charset=utf-8")
            return

        if p == "/api/agent/manifest":
            self._send_json(balance_checker.build_agent_manifest())
            return

        if p == "/api/bootstrap":
            cdp_info = cdp_claim_engine.list_cdp_providers()
            self._send_json(
                {
                    "ok": True,
                    "now": pool_store.iso_now(),
                    "gatewayBaseUrl": "http://127.0.0.1:8789/v1",
                    "proxy": gateway_engine.resolve_proxy() or "direct",
                    "summary": pool_store.compute_pool_summary(),
                    "accounts": pool_store.list_accounts_ui(),
                    "presets": pool_store.PROVIDER_PRESETS,
                    "providerGuides": balance_checker.PROVIDER_GUIDES,
                    "cdpProviders": cdp_info.get("providers") or [],
                    "cdpPort": cdp_info.get("cdpPort") or 9222,
                    "cdpDetected": bool(cdp_info.get("cdpDetected")),
                    "cdpConnected": bool(cdp_info.get("cdpConnected")),
                    "cdpBrowser": cdp_info.get("cdpBrowser") or "Google Chrome",
                    "agentManifest": balance_checker.build_agent_manifest(),
                    "billing": balance_checker.build_billing_overview(),
                    "virtualModels": gateway_engine.VIRTUAL_MODELS,
                    "settings": pool_store.load_settings(),
                    "jobs": gateway_engine.list_batch_jobs(limit=15),
                    "recentLogs": pool_store.read_request_logs(limit=40),
                    "alerts": alerts.list_alerts(limit=20),
                    "discovery": discovery_engine.get_discovery_status(),
                    "sniffer": sniffer_engine.get_sniffer_summary(),
                    "agentQuotas": agent_quotas.list_agent_quotas(),
                    "analyticsBrief": analytics_engine.compute_call_analytics(days=7, include_github=False)["summary"],
                    "modelCatalog": pool_store.build_free_model_catalog(include_markdown=False),
                }
            )
            return

        if p == "/api/accounts":
            self._send_json({"ok": True, "summary": pool_store.compute_pool_summary(), "accounts": pool_store.list_accounts_ui()})
            return

        if p == "/api/settings":
            self._send_json({"ok": True, "settings": pool_store.load_settings()})
            return

        if p == "/api/billing/overview":
            self._send_json(balance_checker.build_billing_overview())
            return

        if p == "/api/cli/status":
            force_refresh = ((qs.get("refresh") or ["0"])[0]).strip() in ("1", "true", "yes")
            self._send_json(cli_bridge.get_cli_bridge_status(force=force_refresh))
            return

        if p == "/api/alerts":
            try:
                limit = max(1, min(100, int((qs.get("limit") or ["30"])[0])))
            except Exception:
                limit = 30
            unread = ((qs.get("unread") or ["0"])[0]).strip() in ("1", "true", "yes")
            self._send_json({"ok": True, "alerts": alerts.list_alerts(limit=limit, unread_only=unread)})
            return

        if p == "/api/logs":
            try:
                limit = max(1, min(300, int((qs.get("limit") or ["100"])[0])))
            except Exception:
                limit = 100
            self._send_json({"ok": True, "logs": pool_store.read_request_logs(limit=limit)})
            return

        if p == "/api/stats/savings-card":
            fmt = ((qs.get("format") or ["json"])[0]).strip().lower()
            dl = ((qs.get("download") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
            stats = pool_store.compute_savings_card()
            if fmt == "svg":
                if dl:
                    analytics_engine.record_download("savings-svg", channel="export", platform="web")
                svg = pool_store.render_savings_card_svg(stats).encode("utf-8")
                fname = f"tokenspring-savings-{stats.get('day', 'report')}.svg" if dl else None
                self._send_bytes(svg, "image/svg+xml; charset=utf-8", filename=fname)
            else:
                self._send_json(stats)
            return

        if p == "/api/stats/overview":
            raw_days = ((qs.get("days") or ["7"])[0]).strip().lower()
            days_arg = 0 if raw_days == "all" else (int(raw_days) if raw_days.isdigit() else 7)
            inc_gh = ((qs.get("github") or ["1"])[0]).strip() not in ("0", "false", "no")
            self._send_json(analytics_engine.compute_call_analytics(days=days_arg, include_github=inc_gh))
            return

        if p == "/api/stats/downloads":
            force_gh = ((qs.get("refresh") or ["0"])[0]).strip() in ("1", "true", "yes")
            self._send_json({"ok": True, "downloads": analytics_engine.get_download_stats(fetch_github=True, force_github=force_gh)})
            return

        if p == "/api/stats/export":
            fmt = ((qs.get("format") or ["csv"])[0]).strip().lower()
            raw_days = ((qs.get("days") or ["7"])[0]).strip().lower()
            days_arg = 0 if raw_days == "all" else (int(raw_days) if raw_days.isdigit() else 7)
            data_bytes, ctype, fname = analytics_engine.export_call_stats(fmt=fmt, days=days_arg)
            self._send_bytes(data_bytes, ctype, filename=fname)
            return

        if p == "/api/agents/quotas":
            force_det = ((qs.get("refresh") or ["0"])[0]).strip() in ("1", "true", "yes")
            self._send_json(agent_quotas.list_agent_quotas(force_detect=force_det))
            return

        if p == "/api/review/daily":
            day_arg = ((qs.get("date") or [""])[0]).strip()
            fmt = ((qs.get("format") or ["json"])[0]).strip().lower()
            want_save = ((qs.get("save") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
            try:
                res = daily_review.generate_daily_review(day_arg or None, save=want_save, in_process=True)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            if fmt in ("md", "markdown"):
                self._send_bytes(res["markdown"].encode("utf-8"), "text/markdown; charset=utf-8")
            else:
                self._send_json(res)
            return

        if p == "/api/reviews":
            try:
                limit = max(1, min(90, int((qs.get("limit") or ["30"])[0])))
            except Exception:
                limit = 30
            self._send_json({"ok": True, "reviews": daily_review.list_saved_reviews(limit=limit)})
            return

        if p == "/api/batch/jobs":
            self._send_json({"ok": True, "jobs": gateway_engine.list_batch_jobs(limit=25)})
            return

        if p == "/api/batch/job":
            jid = (qs.get("id") or [""])[0].strip()
            job = gateway_engine.get_batch_job(jid) if jid else None
            if not job:
                self._send_json({"ok": False, "error": "未找到该批量任务"}, status=404)
                return
            self._send_json({"ok": True, "job": job})
            return

        if p == "/api/batch/export":
            jid = (qs.get("id") or [""])[0].strip()
            fmt = ((qs.get("format") or ["jsonl"])[0]).strip().lower()
            job = gateway_engine.get_batch_job(jid) if jid else None
            if not job:
                self._send_json({"ok": False, "error": "未找到该批量任务"}, status=404)
                return
            rows = job.get("rows") or []
            if fmt == "csv":
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["idx", "status", "input", "output", "routedAlias", "actualModel", "latencyMs", "tokens", "error"])
                for r in rows:
                    w.writerow([r.get("idx"), r.get("status"), r.get("input"), r.get("output"), r.get("routedAlias"), r.get("actualModel"), r.get("latencyMs"), r.get("tokens"), r.get("error")])
                self._send_bytes(buf.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", filename=f"{jid}.csv")
            else:
                lines = [json.dumps(r, ensure_ascii=False) for r in rows]
                self._send_bytes(("\n".join(lines) + "\n").encode("utf-8"), "application/x-ndjson; charset=utf-8", filename=f"{jid}.jsonl")
            return

        if p == "/api/cdp/providers":
            self._send_json(cdp_claim_engine.list_cdp_providers())
            return

        if p == "/api/extension/recipes":
            active_recipes = [
                r for r in cdp_claim_engine.load_recipes()
                if not r.get("retiredFree") and not pool_store.is_retired_or_paid_provider(str(r.get("providerId") or ""))
            ]
            self._send_json({
                "ok": True,
                "service": "tokenspring",
                "port": 8789,
                "providers": active_recipes,
            })
            return

        if p == "/api/cdp/session":
            want_shot = ((qs.get("screenshot") or ["1"])[0]).strip() != "0"
            self._send_json(cdp_claim_engine.get_session_snapshot(include_screenshot=want_shot))
            return

        if p == "/api/cdp/multi/state":
            spid = (qs.get("shotPid") or [""])[0].strip()
            self._send_json(cdp_claim_engine.multi_state(screenshot_pid=spid))
            return

        if p == "/api/radar/overview":
            try:
                self._send_json(radar_bridge.get_radar_overview())
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=500)
            return

        if p == "/api/discovery/status":
            try:
                self._send_json(discovery_engine.get_discovery_status())
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=500)
            return

        if p == "/api/sniffer/status":
            try:
                lim = max(1, min(150, int((qs.get("limit") or ["60"])[0])))
                inc_dis = ((qs.get("includeDismissed") or ["0"])[0]).strip() in ("1", "true", "yes")
                self._send_json(sniffer_engine.get_sniffer_status(include_dismissed=inc_dis, limit=lim))
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=500)
            return

        if p == "/api/sniffer/stream":
            snapshot, q = sniffer_engine.subscribe()
            try:
                self._begin_chunked_sse(200, "text/event-stream; charset=utf-8")
                init_frame = (
                    f"event: snapshot\nid: {snapshot.get('seq', 0)}\n"
                    f"data: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
                ).encode("utf-8")
                self._write_http_chunk(init_frame)
                while True:
                    try:
                        msg = q.get(timeout=25.0)
                        ev = str(msg.get("event") or "message")
                        eid = int(msg.get("id") or 0)
                        payload_json = json.dumps(msg.get("data") or {}, ensure_ascii=False)
                        frame = f"event: {ev}\n" + (f"id: {eid}\n" if eid else "") + f"data: {payload_json}\n\n"
                        self._write_http_chunk(frame.encode("utf-8"))
                    except queue.Empty:
                        self._write_http_chunk(b": heartbeat\n\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                sniffer_engine.unsubscribe(q)
                try:
                    self._end_http_chunked()
                except Exception:
                    pass
            return

        if p == "/api/quality/audit":
            settings = pool_store.load_settings()
            min_t = str(settings.get("minModelQualityTier") or "A").upper()
            b_pats = settings.get("blockedModelPatterns") or []
            accs = pool_store.list_accounts_ui()
            tier_counts = {"S": 0, "A": 0, "B": 0, "C": 0, "BLOCK": 0}
            rows = []
            for a in accs:
                if not a.get("enabled"):
                    continue
                mq = a.get("modelsWithQuality") or []
                passing = [m["id"] for m in mq if not m["blocked"] and model_quality.TIER_RANK.get(m["tier"], 0) >= model_quality.TIER_RANK.get(min_t, 3)]
                filtered = [{"id": m["id"], "tier": m["tier"], "reason": m["reason"]} for m in mq if m["id"] not in passing]
                t_def = a.get("qualityTier") or "B"
                tier_counts[t_def] = tier_counts.get(t_def, 0) + 1
                rows.append({
                    "accountId": a["id"],
                    "providerId": a["providerId"],
                    "alias": a["alias"],
                    "inPool": bool(a.get("inPool")),
                    "defaultModel": a["defaultModel"],
                    "qualityTier": t_def,
                    "qualityScore": a.get("qualityScore"),
                    "qualityReason": a.get("qualityReason"),
                    "activeInAutoRoute": bool(passing),
                    "passingModels": passing,
                    "filteredOutModels": filtered,
                })
            self._send_json({
                "ok": True,
                "minModelQualityTier": min_t,
                "blockedModelPatterns": b_pats,
                "tierCounts": tier_counts,
                "accounts": rows,
            })
            return

        if p == "/api/models/catalog":
            fmt = ((qs.get("format") or ["json"])[0]).strip().lower()
            want_md = fmt in ("md", "markdown")
            cat = pool_store.build_free_model_catalog(include_markdown=want_md)
            if want_md:
                self._send_bytes(cat["markdown"].encode("utf-8"), "text/markdown; charset=utf-8")
            else:
                self._send_json(cat)
            return

        if p in ("/api/mcp/tools", "/mcp"):
            self._send_json({
                "ok": True,
                "server": "tokenspring-mcp",
                "version": "1.2.0",
                "transport": ["stdio", "http-jsonrpc"],
                "httpEndpoint": "http://127.0.0.1:8789/mcp",
                "toolsEndpoint": "http://127.0.0.1:8789/api/mcp/tools",
                "stdioCommand": ["python3", str(PROJECT_DIR / "mcp_server.py")],
                "gitRepo": mcp_server.GIT_REPO_URL,
                "publicShowcaseUrl": mcp_server.PUBLIC_SHOWCASE_URL,
                "tools": mcp_server.TOOLS,
            })
            return

        if p in ("/", "/index.html", "/app.html", "/cockpit.html"):
            ui_file = PROJECT_DIR / "app.html"
            if not ui_file.is_file():
                ui_file = PROJECT_DIR / "cockpit.html"
            self._send_file(ui_file)
            return

        rel = p.lstrip("/")
        target = (PROJECT_DIR / rel).resolve()
        if PROJECT_DIR in target.parents and target.is_file() and not target.name.endswith(".py") and "data" not in target.parts:
            self._send_file(target)
            return
        self._send_json({"ok": False, "error": "Not found"}, status=404)

    def do_POST(self) -> None:
        p = urllib.parse.urlparse(self.path).path
        if not self._is_data_plane_path(p) and not self._check_control_plane_origin():
            self._send_json({"ok": False, "error": "Blocked cross-origin mutation to local TokenSpring control API"}, status=403)
            return
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        # OpenAI-Compatible /v1/chat/completions (true SSE streaming + full tools passthrough)
        if p in ("/v1/chat/completions", "/api/v1/chat/completions"):
            if not self._check_gateway_auth():
                self._send_json({"error": {"message": "Invalid Gateway API Key", "type": "authentication_error"}}, status=401)
                return
            req_priority = (self.headers.get("X-TokenSpring-Priority") or "").strip() or None
            want_stream = bool(body.get("stream"))
            if want_stream:
                started = {"flag": False}

                def _hdr(status: int, ctype: str, extra_headers: dict[str, str] | None = None) -> None:
                    started["flag"] = True
                    self._begin_chunked_sse(status, ctype, extra_headers=extra_headers)

                def _chunk(data: bytes) -> None:
                    self._write_http_chunk(data)

                req_client = analytics_engine.normalize_client_name(self.headers)
                try:
                    ok, st, info = gateway_engine.route_chat_completion_stream(
                        body,
                        _hdr,
                        _chunk,
                        source_tag="gateway",
                        priority=req_priority,
                        client_name=req_client,
                    )
                    if started["flag"]:
                        self._end_http_chunked()
                    else:
                        ra = (info.get("error") or {}).get("retryAfterSec") if isinstance(info.get("error"), dict) else None
                        eh = {"Retry-After": str(ra)} if (st == 429 and ra) else None
                        self._send_json(info, status=st, extra_headers=eh)
                except (BrokenPipeError, ConnectionResetError):
                    return
            else:
                req_client = analytics_engine.normalize_client_name(self.headers)
                st, resp = gateway_engine.route_chat_completion(body, source_tag="gateway", priority=req_priority, client_name=req_client)
                eh: dict[str, str] | None = None
                if st == 200 and isinstance(resp.get("x_tokenspring"), dict):
                    meta = resp["x_tokenspring"]
                    eh = {
                        "X-TokenSpring-Provider": str(meta.get("providerId") or ""),
                        "X-TokenSpring-Model": str(meta.get("actualModel") or ""),
                        "X-TokenSpring-Account": str(meta.get("routedAccountId") or ""),
                        "X-TokenSpring-Billing": str(meta.get("billingTier") or "free"),
                        "X-TokenSpring-Priority": str(meta.get("priority") or "normal"),
                        "X-TokenSpring-Queue-Wait-Ms": str(meta.get("queueWaitMs") or 0),
                    }
                elif st == 429 and isinstance(resp.get("error"), dict) and resp["error"].get("retryAfterSec"):
                    eh = {"Retry-After": str(resp["error"]["retryAfterSec"])}
                self._send_json(resp, status=st, extra_headers=eh)
            return

        # Anthropic-Compatible /v1/messages (Claude Code / Anthropic SDK native endpoint)
        if p in ("/v1/messages", "/api/v1/messages"):
            if not self._check_gateway_auth():
                self._send_json({"type": "error", "error": {"type": "authentication_error", "message": "Invalid Gateway API Key"}}, status=401)
                return
            req_priority = (self.headers.get("X-TokenSpring-Priority") or "").strip() or None
            if bool(body.get("stream")):
                started = {"flag": False}

                def _ahdr(status: int, ctype: str, extra_headers: dict[str, str] | None = None) -> None:
                    started["flag"] = True
                    self._begin_chunked_sse(status, ctype, extra_headers=extra_headers)

                def _achunk(data: bytes) -> None:
                    self._write_http_chunk(data)

                try:
                    ok, st, info = anthropic_adapter.route_anthropic_messages_stream(
                        body,
                        _ahdr,
                        _achunk,
                        priority=req_priority,
                    )
                    if started["flag"]:
                        self._end_http_chunked()
                    else:
                        ra = info.get("retryAfterSec") if isinstance(info, dict) else None
                        eh = {"Retry-After": str(ra)} if (st == 429 and ra) else None
                        self._send_json(info, status=st, extra_headers=eh)
                except (BrokenPipeError, ConnectionResetError):
                    return
            else:
                st, resp = anthropic_adapter.route_anthropic_messages(body, priority=req_priority)
                ra = resp.get("retryAfterSec") if isinstance(resp, dict) else None
                eh = {"Retry-After": str(ra)} if (st == 429 and ra) else None
                self._send_json(resp, status=st, extra_headers=eh)
            return

        if p == "/api/auth/quick":
            res = balance_checker.quick_authorize(body)
            res["agentManifest"] = balance_checker.build_agent_manifest()
            res["billing"] = balance_checker.build_billing_overview()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/balance/check":
            aid = str(body.get("id") or body.get("accountId") or "").strip()
            res = balance_checker.check_account_balance_and_probe(aid, also_probe_chat=bool(body.get("probeChat", True)))
            res["accounts"] = pool_store.list_accounts_ui()
            res["summary"] = pool_store.compute_pool_summary()
            res["agentManifest"] = balance_checker.build_agent_manifest()
            res["billing"] = balance_checker.build_billing_overview()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/balance/refresh-all":
            res = balance_checker.refresh_all_balances()
            res["agentManifest"] = balance_checker.build_agent_manifest()
            res["billing"] = balance_checker.build_billing_overview()
            self._send_json(res, status=200)
            return

        if p == "/api/accounts/upsert":
            res = pool_store.upsert_account(body)
            if res.get("ok"):
                res["summary"] = pool_store.compute_pool_summary()
                res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/accounts/batch-import":
            res = pool_store.batch_import_keys(body)
            if res.get("ok"):
                res["summary"] = pool_store.compute_pool_summary()
                res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/accounts/auto-import":
            res = pool_store.auto_import_local_keys(initial_boot=False)
            res["summary"] = pool_store.compute_pool_summary()
            res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200)
            return

        if p == "/api/accounts/batch-action":
            ids = body.get("ids") or []
            act = str(body.get("action") or "").strip()
            res = pool_store.batch_mutate_accounts(ids, act)
            if res.get("ok"):
                res["summary"] = pool_store.compute_pool_summary()
                res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/accounts/delete":
            ids = body.get("ids") or ([body.get("id")] if body.get("id") else [])
            res = pool_store.delete_accounts(ids)
            if res.get("ok"):
                res["summary"] = pool_store.compute_pool_summary()
                res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/accounts/probe":
            aid = str(body.get("id") or body.get("accountId") or "").strip()
            res = gateway_engine.probe_account(aid, model_override=body.get("model"))
            res["summary"] = pool_store.compute_pool_summary()
            res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200)
            return

        if p == "/api/accounts/batch-probe":
            ids = body.get("ids") or []
            res = gateway_engine.batch_probe_accounts(ids)
            res["summary"] = pool_store.compute_pool_summary()
            res["accounts"] = pool_store.list_accounts_ui()
            self._send_json(res, status=200)
            return

        if p == "/api/auto/sync":
            res = balance_checker.run_auto_sync_cycle(
                include_healthy=bool(body.get("includeHealthy", True)),
                scheduled=bool(body.get("scheduled", False)),
            )
            self._send_json(res, status=200)
            return

        if p == "/api/alerts/ack":
            ids = body.get("ids") or ([body.get("id")] if body.get("id") else None)
            self._send_json(alerts.acknowledge_alerts(ids), status=200)
            return

        if p == "/api/review/daily":
            day_arg = str(body.get("date") or "").strip()
            want_save = bool(body.get("save", True))
            try:
                res = daily_review.generate_daily_review(day_arg or None, save=want_save, in_process=True)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json(res, status=200)
            return

        if p == "/api/cli/wire":
            cid = str(body.get("clientId") or body.get("id") or "").strip()
            res = cli_bridge.apply_client_integration(cid)
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/settings":
            updated = pool_store.update_settings(body)
            self._send_json({"ok": True, "settings": updated, "billing": balance_checker.build_billing_overview()})
            return

        if p == "/api/billing/budget":
            patch = {}
            for k in ("paidFallbackEnabled", "dailyPaidBudgetCny", "dailyPaidCallsLimit"):
                if k in body:
                    patch[k] = body[k]
            if patch:
                pool_store.update_settings(patch)
            if body.get("accountId") and "paidFallbackAllowed" in body:
                pool_store.upsert_account({
                    "id": str(body["accountId"]).strip(),
                    "paidFallbackAllowed": bool(body["paidFallbackAllowed"]),
                })
            self._send_json({
                "ok": True,
                "settings": pool_store.load_settings(),
                "billing": balance_checker.build_billing_overview(),
                "accounts": pool_store.list_accounts_ui(),
                "agentManifest": balance_checker.build_agent_manifest(),
            })
            return

        if p == "/api/batch/start":
            res = gateway_engine.start_batch_job(body)
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/batch/cancel":
            res = gateway_engine.cancel_batch_job(str(body.get("id") or "").strip())
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/arena/run":
            res = gateway_engine.run_arena(body)
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/connect":
            res = cdp_claim_engine.connect_current_browser()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/start":
            res = cdp_claim_engine.start_session(
                str(body.get("providerId") or "").strip(),
                mode=str(body.get("mode") or "").strip(),
                auto_claim_on_login=bool(body.get("autoClaimOnLogin", True)),
                auto_agree=bool(body.get("autoAgree", True)),
                default_phone=str(body.get("defaultPhone") or "").strip(),
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/options":
            res = cdp_claim_engine.set_session_options(
                auto_claim_on_login=body.get("autoClaimOnLogin"),
                auto_agree=body.get("autoAgree"),
                default_phone=body.get("defaultPhone"),
            )
            self._send_json(res, status=200)
            return

        if p == "/api/cdp/queue/start":
            res = cdp_claim_engine.start_batch_queue(
                body.get("providerIds") or [],
                auto_claim_on_login=bool(body.get("autoClaimOnLogin", True)),
                auto_agree=bool(body.get("autoAgree", True)),
                default_phone=str(body.get("defaultPhone") or "").strip(),
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/queue/next":
            res = cdp_claim_engine.advance_queue(skip_current=False, default_phone=body.get("defaultPhone"))
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/queue/skip":
            res = cdp_claim_engine.advance_queue(skip_current=True, default_phone=body.get("defaultPhone"))
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/queue/stop":
            self._send_json(cdp_claim_engine.stop_queue())
            return

        if p == "/api/cdp/multi/prepare":
            res = cdp_claim_engine.multi_prepare(
                body.get("providerIds") or [],
                phone=str(body.get("phone") or "").strip(),
                auto_send_code=bool(body.get("autoSendCode", True)),
                auto_agree=bool(body.get("autoAgree", True)),
                keep_existing=bool(body.get("keepExisting", False)),
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/multi/send-code":
            res = cdp_claim_engine.multi_send_code(
                str(body.get("providerId") or "").strip(),
                phone=str(body.get("phone") or "").strip(),
                auto_agree=bool(body.get("autoAgree", True)),
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/multi/submit-code":
            res = cdp_claim_engine.multi_submit_code(
                str(body.get("providerId") or "").strip(),
                code=str(body.get("code") or "").strip(),
                auto_agree=bool(body.get("autoAgree", True)),
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/multi/switch-qr":
            res = cdp_claim_engine.multi_switch_qr(str(body.get("providerId") or "").strip())
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/multi/claim":
            res = cdp_claim_engine.multi_claim(str(body.get("providerId") or "").strip())
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/multi/focus":
            res = cdp_claim_engine.multi_focus(str(body.get("providerId") or "").strip())
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/multi/close":
            self._send_json(cdp_claim_engine.multi_close(str(body.get("providerId") or "").strip()))
            return

        if p == "/api/cdp/action":
            res = cdp_claim_engine.perform_action(body)
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/claim-key":
            res = cdp_claim_engine.claim_and_authorize_key(auto_create=bool(body.get("autoCreate", True)))
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/focus":
            res = cdp_claim_engine.focus_browser()
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if p == "/api/cdp/stop":
            self._send_json(cdp_claim_engine.stop_session())
            return

        if p == "/mcp":
            if not self._check_gateway_auth():
                self._send_json({"jsonrpc": "2.0", "id": body.get("id") if isinstance(body, dict) else None, "error": {"code": -32001, "message": "Invalid Gateway API Key"}}, status=401)
                return
            resp = mcp_server.handle_jsonrpc_message(body, in_process=True)
            if resp is None:
                self._send_bytes(b"", "application/json", status=204)
            else:
                self._send_json(resp, status=200)
            return

        if p == "/api/radar/scan":
            try:
                ov = radar_bridge.trigger_radar_scan(use_ai=bool(body.get("useAi", True)))
                self._send_json(ov, status=200 if ov.get("ok") else 502)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=502)
            return

        if p == "/api/radar/state":
            try:
                ov = radar_bridge.update_radar_state(str(body.get("id") or "").strip(), str(body.get("status") or "todo").strip())
                self._send_json(ov, status=200)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=400)
            return

        if p == "/api/radar/draft":
            try:
                res = radar_bridge.generate_custom_provider_draft(
                    str(body.get("providerId") or body.get("id") or "").strip(),
                    activate=bool(body.get("activate", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=400)
            return

        if p == "/api/discovery/run":
            try:
                res = discovery_engine.run_discovery_cycle(
                    sync_connected=bool(body.get("syncConnected", True)),
                    probe_new_models=bool(body.get("probeNewModels", True)),
                    auto_enroll_keyless=(
                        bool(body["autoEnrollKeyless"]) if "autoEnrollKeyless" in body else None
                    ),
                    save_digest=bool(body.get("saveDigest", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 502)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=502)
            return

        if p == "/api/discovery/activate":
            try:
                res = discovery_engine.activate_discovered_provider(
                    str(body.get("providerId") or body.get("id") or "").strip(),
                    enroll_if_keyless=bool(body.get("enrollIfKeyless", True)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=400)
            return

        if p == "/api/agents/quotas/upsert":
            try:
                res = agent_quotas.upsert_agent_quota(body)
                self._send_json({"ok": True, "agentQuotas": res, "summary": pool_store.compute_pool_summary()})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:200]}, status=400)
            return

        if p == "/api/agents/quotas/delete":
            try:
                res = agent_quotas.delete_agent_quota(str(body.get("id") or ""))
                self._send_json({"ok": True, "agentQuotas": res, "summary": pool_store.compute_pool_summary()})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:200]}, status=400)
            return

        if p == "/api/stats/download":
            try:
                dl = analytics_engine.record_download(
                    str(body.get("item") or "release-asset"),
                    channel=str(body.get("channel") or "web"),
                    platform=str(body.get("platform") or "web"),
                )
                self._send_json({"ok": True, "downloads": dl})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:200]}, status=400)
            return

        if p == "/api/sniffer/run":
            try:
                track = str(body.get("track") or "all").strip().lower()
                force = bool(body.get("force", True))
                use_ai = bool(body["useAi"]) if "useAi" in body else None
                res = sniffer_engine.run_sniffer_now(track=track, force=force, use_ai=use_ai)
                self._send_json(res, status=200 if res.get("ok") else 502)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=502)
            return

        if p == "/api/sniffer/action":
            try:
                res = sniffer_engine.apply_event_action(
                    str(body.get("action") or "").strip(),
                    str(body.get("eventId") or body.get("id") or "").strip(),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=400)
            return

        if p == "/api/sniffer/config":
            try:
                allowed_keys = {
                    "snifferEnabled",
                    "snifferFastIntervalMin",
                    "snifferCommunityIntervalMin",
                    "snifferAiExtractEnabled",
                    "snifferDesktopNotify",
                    "snifferMinNotifyScore",
                }
                patch = {k: v for k, v in body.items() if k in allowed_keys}
                updated = pool_store.update_settings(patch)
                sniffer_engine._broadcast_sse("status_update", {"summary": sniffer_engine.get_sniffer_summary()})
                self._send_json({"ok": True, "settings": updated, "sniffer": sniffer_engine.get_sniffer_summary()})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)[:220]}, status=400)
            return

        self._send_json({"ok": False, "error": f"Unknown endpoint: {p}"}, status=404)


def _auto_maintenance_loop() -> None:
    """Smart background self-healing patrol (every 5 minutes):
    - 12s after boot: warm CLI cache + auto-import local free-tier keys + check due channels
    - Every 5 minutes:
      * Refresh healthy channels when balanceInfo exceeds `healthyRefreshMinutes` (balance API only where available)
      * Re-probe unhealthy/cooling channels strictly honoring exponential backoff (`nextPatrolAt`)
      * Auto-heal 400/404 deprecated models + emit deduplicated macOS/webhook alerts
      * Keep free-quota radar fresh automatically every `radarAutoScanHours`
    """
    time.sleep(12)
    try:
        cli_bridge.get_cli_bridge_status(force=True)
    except Exception:
        pass
    while True:
        try:
            res = balance_checker.run_auto_sync_cycle(include_healthy=False, scheduled=True)
            if res.get("importedCount") or res.get("healedModels") or res.get("checked"):
                print(
                    f"[tokenspring][auto-patrol] checked={res.get('checked')} skippedBackoff={res.get('skippedBackoff')} imported={res.get('importedCount')} healed={len(res.get('healedModels') or [])} inPool={res.get('summary', {}).get('inPoolAccounts')}",
                    flush=True,
                )
        except Exception:
            pass
        try:
            rres = radar_bridge.maybe_auto_scan_radar()
            if not rres.get("skipped") and rres.get("ok"):
                print(
                    f"[tokenspring][radar-auto] scannedAt={rres.get('scannedAt')} providers={rres.get('providerCount')}",
                    flush=True,
                )
        except Exception:
            pass
        try:
            dres = discovery_engine.maybe_auto_discover()
            if not dres.get("skipped") and dres.get("ok"):
                ds = dres.get("summary") or {}
                print(
                    f"[tokenspring][discovery-auto] scannedAt={dres.get('scannedAt')} universe={ds.get('universeProviders')} addedModels={ds.get('connectedModelAdditionsCount')} keylessEnrolled={ds.get('keylessAutoEnrolledCount')}",
                    flush=True,
                )
        except Exception:
            pass
        time.sleep(300)


def _sniffer_loop() -> None:
    """Dedicated real-time dual-track free-token sniffer loop (checks due intervals every 60s):
    - Fast Track (default 10m): official live /models + curated free-API catalogs with HTTP ETag 304
    - Community Track (default 20m): HN / GitHub / V2EX / NodeSeek / Dev.to / Lobsters + `auto:free` AI extraction
    """
    time.sleep(22)
    while True:
        try:
            sres = sniffer_engine.maybe_run_scheduled_sniff()
            if not sres.get("skipped"):
                fast_r = sres.get("fast") or {}
                comm_r = sres.get("community") or {}
                ed_r = sres.get("editors") or {}
                print(
                    f"[tokenspring][sniffer] "
                    f"fast_ok={fast_r.get('okSources', '-')}/{fast_r.get('totalSources', '-')} "
                    f"304={fast_r.get('hits304', 0)} fast_hits={fast_r.get('newEventsCount', 0)} | "
                    f"comm_ok={comm_r.get('okSources', '-')}/{comm_r.get('totalSources', '-')} "
                    f"comm_hits={comm_r.get('newEventsCount', 0)} | "
                    f"ed_ok={ed_r.get('okSources', '-')}/{ed_r.get('totalSources', '-')} "
                    f"ed_hits={ed_r.get('newEventsCount', 0)}",
                    flush=True,
                )
        except Exception:
            pass
        time.sleep(60)


def main() -> int:
    ap = argparse.ArgumentParser(description="算力泉 TokenSpring — 免费大模型聚流池与批量调用台")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8789)
    args = ap.parse_args()

    # Ensure initial pool & settings exist
    pool_store.load_settings()
    pool_store.load_pool_raw()

    threading.Thread(target=_auto_maintenance_loop, name="tokenspring-auto-patrol", daemon=True).start()
    threading.Thread(target=_sniffer_loop, name="tokenspring-realtime-sniffer", daemon=True).start()

    srv = ThreadingHTTPServer((args.host, args.port), TokenSpringHandler)
    print(f"[tokenspring] listening on http://{args.host}:{args.port}/ (OpenAI Gateway: http://{args.host}:{args.port}/v1)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Current-Browser Chrome CDP Guided Login & API Key Claim Engine
=====================================================================================
Attaches directly to the user's CURRENT running Chrome browser via Chrome's native
Browser-level CDP WebSocket (`~/Library/Application Support/Google/Chrome/DevToolsActivePort`
on 127.0.0.1:9222, or legacy `/json/version`) using flattened CDP sessions.

Zero Playwright. Zero extra Chrome windows. Reuses the user's existing logged-in
cookies and tabs directly in their active Chrome!

Hard Safety Rules:
  1. Connects strictly to loopback 127.0.0.1 CDP endpoints only.
  2. Respects Chrome's native "Allow remote debugging?" dialog — NEVER bypasses
     or tampers with browser permissions or security checks.
  3. NEVER solves, clicks through, computes, or bypasses CAPTCHAs, sliders,
     Turnstile, reCAPTCHA, hCaptcha, or any anti-bot / human-verification gate.
     When detected, pauses in `captcha_required` and asks the user to complete
     verification manually in the Chrome tab.
  4. NEVER leaks plaintext captured API keys in HTTP responses or log lines.
     Captured keys stay in transient server RAM only until authorized via
     `balance_checker.quick_authorize`, then are wiped immediately.
  5. NEVER closes tabs the user opened themselves (only closes tabs opened by
     TokenSpring when ending a session).
"""
from __future__ import annotations

import base64
import io
import json
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import websocket
from PIL import Image

import balance_checker
import pool_store

PROJECT_DIR = Path(__file__).resolve().parent
RECIPES_CANDIDATES = [
    PROJECT_DIR / "recipes" / "providers.json",
    PROJECT_DIR / "chrome-extension" / "recipes.json",
    PROJECT_DIR / "skill" / "tokenspring-key-claim" / "references" / "providers.json",
]
RECIPES_PATH = RECIPES_CANDIDATES[0]

DEVTOOLS_ACTIVE_PORT_CANDIDATES = [
    ("Google Chrome", Path.home() / "Library/Application Support/Google/Chrome/DevToolsActivePort"),
    ("Google Chrome Beta", Path.home() / "Library/Application Support/Google/Chrome Beta/DevToolsActivePort"),
    ("Google Chrome Canary", Path.home() / "Library/Application Support/Google/Chrome Canary/DevToolsActivePort"),
    ("Chromium", Path.home() / "Library/Application Support/Chromium/DevToolsActivePort"),
    ("Brave Browser", Path.home() / "Library/Application Support/BraveSoftware/Brave-Browser/DevToolsActivePort"),
    ("Microsoft Edge", Path.home() / "Library/Application Support/Microsoft Edge/DevToolsActivePort"),
]

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ENGINE_LOCK = threading.RLock()
_BROWSER_CLIENT: CDPBrowserClient | None = None
_ACTIVE_SESSION: dict[str, Any] | None = None
_MULTI_SESSIONS: dict[str, dict[str, Any]] = {}
_MULTI_RESULTS: dict[str, dict[str, Any]] = {}
_BATCH_QUEUE: dict[str, Any] | None = None
_CONNECTING_HINT: str = ""

VIEWPORT_W = 1100
VIEWPORT_H = 740


def load_recipes() -> list[dict[str, Any]]:
    for cand in RECIPES_CANDIDATES:
        try:
            if cand.is_file():
                raw = json.loads(cand.read_text(encoding="utf-8"))
                items = raw.get("providers") or []
                if isinstance(items, list) and items:
                    return items
        except Exception:
            continue
    return []


def get_recipe(provider_id: str) -> dict[str, Any] | None:
    pid = (provider_id or "").strip()
    for r in load_recipes():
        if r.get("providerId") == pid:
            return r
    return None


def _tcp_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def discover_current_chrome_cdp() -> dict[str, Any]:
    """Discover the user's current running browser CDP endpoint (DevToolsActivePort or legacy :9222 HTTP)."""
    # 1. Modern Chrome 136+ / 144+ DevToolsActivePort (chrome://inspect/#remote-debugging)
    for label, path in DEVTOOLS_ACTIVE_PORT_CANDIDATES:
        try:
            if not path.is_file():
                continue
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0].isdigit() and lines[1].startswith("/"):
                port = int(lines[0])
                if _tcp_open("127.0.0.1", port):
                    ws_url = f"ws://127.0.0.1:{port}{lines[1]}"
                    return {
                        "found": True,
                        "browserName": label,
                        "port": port,
                        "wsUrl": ws_url,
                        "kind": "devtools_active_port",
                        "sourcePath": str(path),
                    }
        except Exception:
            continue

    # 2. Legacy HTTP `/json/version` on localhost:9222 (if Chrome was started with --remote-debugging-port=9222)
    if _tcp_open("127.0.0.1", 9222):
        try:
            with _DIRECT_OPENER.open("http://127.0.0.1:9222/json/version", timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                ws_url = str(data.get("webSocketDebuggerUrl") or "")
                if ws_url.startswith("ws://127.0.0.1:") or ws_url.startswith("ws://localhost:"):
                    return {
                        "found": True,
                        "browserName": str(data.get("Browser") or "Chrome"),
                        "port": 9222,
                        "wsUrl": ws_url,
                        "kind": "http_json_version",
                        "sourcePath": "http://127.0.0.1:9222/json/version",
                    }
        except Exception:
            pass

    return {
        "found": False,
        "browserName": "",
        "port": 9222,
        "wsUrl": "",
        "kind": "none",
        "sourcePath": "",
    }


class CDPBrowserClient:
    """Persistent Browser-level CDP WebSocket client supporting flattened target sessions."""

    def __init__(self, ws_url: str, browser_name: str, port: int, *, handshake_timeout: float = 35.0) -> None:
        self.ws_url = ws_url
        self.browser_name = browser_name
        self.port = port
        self._lock = threading.Lock()
        self._next_id = 1
        self.connected = False
        self._ws = websocket.create_connection(ws_url, timeout=handshake_timeout)
        self.connected = True

    def is_alive(self) -> bool:
        if not self.connected:
            return False
        try:
            self.send("Browser.getVersion", timeout=2.5)
            return True
        except Exception:
            self.connected = False
            return False

    def close(self) -> None:
        with self._lock:
            self.connected = False
            try:
                self._ws.close()
            except Exception:
                pass

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        with self._lock:
            if not self.connected:
                raise RuntimeError("浏览器 CDP 连接已断开")
            cid = self._next_id
            self._next_id += 1
            payload: dict[str, Any] = {"id": cid, "method": method, "params": params or {}}
            if session_id:
                payload["sessionId"] = session_id
            try:
                self._ws.settimeout(timeout)
                self._ws.send(json.dumps(payload))
                deadline = time.time() + timeout
                while time.time() < deadline:
                    raw = self._ws.recv()
                    if not raw:
                        continue
                    msg = json.loads(raw)
                    if msg.get("id") == cid:
                        if "error" in msg:
                            raise RuntimeError(str(msg["error"].get("message") or msg["error"]))
                        return msg.get("result") or {}
                raise TimeoutError(f"CDP timeout waiting for {method}")
            except websocket.WebSocketConnectionClosedException:
                self.connected = False
                raise RuntimeError("当前 Chrome CDP 连接已关闭")

    def get_page_targets(self) -> list[dict[str, Any]]:
        res = self.send("Target.getTargets", timeout=3.5)
        return [
            t
            for t in (res.get("targetInfos") or [])
            if t.get("type") == "page" and not str(t.get("url") or "").startswith("devtools://")
        ]

    def create_target(self, url: str, *, background: bool = False) -> str:
        params: dict[str, Any] = {"url": url}
        if background:
            params["background"] = True
        res = self.send("Target.createTarget", params, timeout=5.0)
        return str(res.get("targetId") or "")

    def attach_target(self, target_id: str) -> str:
        res = self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True}, timeout=5.0)
        return str(res.get("sessionId") or "")

    def detach_target(self, session_id: str) -> None:
        try:
            self.send("Target.detachFromTarget", {"sessionId": session_id}, timeout=2.5)
        except Exception:
            pass

    def close_target(self, target_id: str) -> None:
        try:
            self.send("Target.closeTarget", {"targetId": target_id}, timeout=2.5)
        except Exception:
            pass

    def activate_target(self, target_id: str) -> None:
        self.send("Target.activateTarget", {"targetId": target_id}, timeout=2.5)


class CDPTabSession:
    """Thin page-level wrapper that routes all CDP calls through the shared Browser WebSocket via flattened sessionId."""

    def __init__(self, browser: CDPBrowserClient, target_id: str, session_id: str, *, owned_by_tokenspring: bool) -> None:
        self.browser = browser
        self.target_id = target_id
        self.session_id = session_id
        self.owned_by_tokenspring = owned_by_tokenspring
        self.send("Page.enable", timeout=4.0)

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 8.0) -> dict[str, Any]:
        return self.browser.send(method, params, session_id=self.session_id, timeout=timeout)

    def detach_and_cleanup(self) -> None:
        self.browser.detach_target(self.session_id)
        if self.owned_by_tokenspring and self.target_id:
            self.browser.close_target(self.target_id)

    def eval_js(self, expr: str, *, await_promise: bool = True, context_id: int | None = None, timeout: float = 5.0) -> Any:
        params: dict[str, Any] = {
            "expression": expr,
            "returnByValue": True,
            "awaitPromise": await_promise,
        }
        if context_id is not None:
            params["contextId"] = context_id
        res = self.send("Runtime.evaluate", params, timeout=timeout)
        if res.get("exceptionDetails"):
            exc = res["exceptionDetails"]
            txt = exc.get("text") or ((exc.get("exception") or {}).get("description")) or "JS error"
            raise RuntimeError(str(txt)[:240])
        return (res.get("result") or {}).get("value")

    def eval_in_all_frames(self, fn_source: str, arg_obj: Any = None, *, force_child_frames: bool = False) -> list[dict[str, Any]]:
        """Evaluate a JS function `(arg) => ...` in top document, probing login iframes only when needed."""
        results: list[dict[str, Any]] = []
        arg_json = json.dumps(arg_obj, ensure_ascii=False)
        call_expr = f"({fn_source})({arg_json})"
        top_val: Any = None
        try:
            top_val = self.eval_js(call_expr, await_promise=False, timeout=5.0)
            results.append({"frameId": "top", "url": "", "value": top_val})
        except Exception:
            pass
        if not force_child_frames and isinstance(top_val, dict):
            if top_val.get("ok") or top_val.get("hasPhone") or top_val.get("hasEmail") or top_val.get("hasCode") or top_val.get("qrBox") or top_val.get("foundKey") or top_val.get("captchaReason"):
                return results
        skip_pats = ("xdomain-storage", "analytics", "gtag", "doubleclick", "sentry", "beacon", "hm.baidu", "cnzz", "clarity", "challenges.cloudflare")
        try:
            ft = self.send("Page.getFrameTree", timeout=3.0)
            frames: list[dict[str, Any]] = []

            def _walk(node: dict[str, Any]) -> None:
                for ch in node.get("childFrames") or []:
                    fr = ch.get("frame") or {}
                    if fr.get("id"):
                        frames.append(fr)
                    _walk(ch)

            _walk(ft.get("frameTree") or {})
            for fr in frames[:3]:
                fid = fr["id"]
                furl = str(fr.get("url") or "")
                fl = furl.lower()
                if not furl or fl.startswith("about:") or fl.startswith("javascript:") or any(sp in fl for sp in skip_pats):
                    continue
                try:
                    w = self.send(
                        "Page.createIsolatedWorld",
                        {"frameId": fid, "worldName": "ts_inspect", "grantUniversalAccess": False},
                        timeout=3.0,
                    )
                    cid = w.get("executionContextId")
                    if cid:
                        val = self.eval_js(call_expr, await_promise=False, context_id=cid, timeout=3.0)
                        results.append({"frameId": fid, "url": furl, "value": val})
                except Exception:
                    continue
        except Exception:
            pass
        return results

    def navigate(self, url: str) -> None:
        self.send("Page.navigate", {"url": url}, timeout=6.0)

    def click_xy(self, x: float, y: float) -> None:
        ix, iy = max(1, int(round(x))), max(1, int(round(y)))
        self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": ix, "y": iy}, timeout=3.0)
        self.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": ix, "y": iy, "button": "left", "clickCount": 1}, timeout=3.0)
        self.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": ix, "y": iy, "button": "left", "clickCount": 1}, timeout=3.0)

    def insert_text(self, text: str) -> None:
        self.send("Input.insertText", {"text": text}, timeout=3.0)

    def press_key(self, key: str) -> None:
        key_map = {
            "Enter": ("Enter", 13),
            "Tab": ("Tab", 9),
            "Backspace": ("Backspace", 8),
            "Escape": ("Escape", 27),
        }
        k, vk = key_map.get(key, (key, 0))
        self.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": k, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}, timeout=3.0)
        self.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": k, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}, timeout=3.0)

    def scroll(self, dy: int = 360) -> None:
        self.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": VIEWPORT_W // 2, "y": VIEWPORT_H // 2, "deltaX": 0, "deltaY": int(dy)}, timeout=3.0)

    def screenshot_bytes(self, quality: int = 72) -> bytes:
        res = self.send("Page.captureScreenshot", {"format": "jpeg", "quality": quality, "fromSurface": True}, timeout=4.5)
        return base64.b64decode(res.get("data") or "")


def ensure_current_browser_cdp(*, handshake_timeout: float = 35.0) -> tuple[CDPBrowserClient | None, str]:
    """Attach to (or reuse) the persistent Browser-level CDP WebSocket of the user's current Chrome."""
    global _BROWSER_CLIENT, _CONNECTING_HINT
    if _BROWSER_CLIENT and _BROWSER_CLIENT.is_alive():
        return _BROWSER_CLIENT, ""

    info = discover_current_chrome_cdp()
    if not info.get("found"):
        return None, (
            "未检测到当前 Chrome 开启远程调试 CDP。请在当前 Chrome 地址栏打开 "
            "chrome://inspect/#remote-debugging 并勾选开启远程调试（无需重启、无需新开浏览器）后重试。"
        )

    _CONNECTING_HINT = f"等待你在当前 {info['browserName']} 弹窗点击「允许」远程调试…"
    try:
        client = CDPBrowserClient(
            info["wsUrl"],
            info["browserName"],
            int(info["port"]),
            handshake_timeout=handshake_timeout,
        )
        _BROWSER_CLIENT = client
        return client, ""
    except Exception as exc:
        err_s = str(exc)
        if "timed out" in err_s.lower():
            return None, (
                f"等待当前 {info['browserName']} 远程调试确认超时（请在 Chrome 顶部弹出的「允许远程调试」对话框里点「允许」，连接后全程复用当前浏览器，不会再弹窗）。"
            )
        return None, f"连接当前 {info['browserName']} CDP (:{info['port']}) 失败：{err_s[:160]}"
    finally:
        _CONNECTING_HINT = ""


def _public_queue() -> dict[str, Any] | None:
    if not _BATCH_QUEUE:
        return None
    items = _BATCH_QUEUE.get("items") or []
    done_cnt = sum(1 for x in items if x.get("status") == "done")
    skipped_cnt = sum(1 for x in items if x.get("status") == "skipped")
    pending_cnt = sum(1 for x in items if x.get("status") in ("pending", "active"))
    return {
        "active": bool(_BATCH_QUEUE.get("active")),
        "autoClaimOnLogin": bool(_BATCH_QUEUE.get("autoClaimOnLogin", True)),
        "autoAgree": bool(_BATCH_QUEUE.get("autoAgree", True)),
        "currentIndex": int(_BATCH_QUEUE.get("currentIndex") or 0),
        "total": len(items),
        "doneCount": done_cnt,
        "skippedCount": skipped_cnt,
        "remainingCount": pending_cnt,
        "items": [dict(x) for x in items],
    }


def _update_queue_item(provider_id: str, status: str, *, message: str = "", balance_headline: str = "") -> None:
    if not _BATCH_QUEUE:
        return
    for it in _BATCH_QUEUE.get("items") or []:
        if it.get("providerId") == provider_id:
            it["status"] = status
            if message:
                it["message"] = message
            if balance_headline:
                it["balanceHeadline"] = balance_headline
            break


# JS executed inside top frame & login iframes to detect fields, QR codes, CAPTCHA gates, and API keys
_INSPECT_FN = r"""
(cfg) => {
  const isVisible = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 4 && r.height > 4;
  };
  const bodyText = ((document.body && document.body.innerText) || '').slice(0, 12000);
  const url = location.href || '';
  const title = document.title || '';

  // 1. Detect CAPTCHA / anti-bot / human-verification gates (READ-ONLY: NEVER touch or solve!)
  let captchaReason = '';
  const captchaIframeSel = 'iframe[src*="turnstile"], iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="geetest"], iframe[src*="tcaptcha"], iframe[src*="captcha"], iframe[src*="baxia"], iframe[src*="verify"]';
  const captchaDomSel = '#nc_1_n1z, .nc_wrapper, .geetest_widget, .cf-turnstile, .g-recaptcha, .h-captcha, [id*="baxia-dialog"], [class*="captcha-verify"], [class*="slider-verify"]';
  const ci = document.querySelector(captchaIframeSel);
  const cd = document.querySelector(captchaDomSel);
  if (ci && isVisible(ci)) {
    captchaReason = '检测到第三方人机验证组件（Turnstile / reCAPTCHA / 滑块）';
  } else if (document.querySelector('.yidun_popup, .yidun_modal, [class*="yidun_"]') && isVisible(document.querySelector('.yidun_popup, .yidun_modal, [class*="yidun_"]'))) {
    captchaReason = '检测到网易易盾安全点选/滑块验证';
  } else if (cd && isVisible(cd)) {
    captchaReason = '检测到官网图形/滑块安全验证';
  } else if (/verify you are human|just a moment|checking your browser|cloudflare.*challenge|attention required.*cloudflare|安全验证|请完成安全验证|请依次点击|拖动滑块|向右滑动|点击依次|图形验证码/i.test(bodyText)) {
    captchaReason = '页面提示需要手动完成人机/滑块安全验证';
  }

  // 2. Detect input fields & agreement checkboxes (native + opacity:0 AntD/Arco/Radix; never touches CAPTCHAs)
  const inputs = Array.from(document.querySelectorAll('input')).filter(isVisible);
  let hasPhone = false, phonePh = '';
  let hasEmail = false, emailPh = '';
  let hasCode = false, codePh = '';
  let hasPass = false;
  let hasAgree = false, agreeChecked = true;

  for (const inp of inputs) {
    const t = (inp.type || 'text').toLowerCase();
    const meta = ((inp.placeholder || '') + ' ' + (inp.name || '') + ' ' + (inp.id || '') + ' ' + (inp.getAttribute('aria-label') || '') + ' ' + (inp.autocomplete || '')).toLowerCase();
    if (t === 'checkbox') {
      const parentTxt = (inp.closest('label, div, form') || {}).innerText || '';
      if (/同意|协议|隐私|terms|agree|policy/i.test(parentTxt) && !/human|robot|captcha|验证/i.test(parentTxt)) {
        hasAgree = true;
        agreeChecked = Boolean(inp.checked);
      }
      continue;
    }
    if (t === 'password') { hasPass = true; continue; }
    if (/邀请码|invite|referral|promo/i.test(meta)) { continue; }
    if (t === 'tel' || /手机|phone|mobile/.test(meta)) { if (!hasPhone) { hasPhone = true; phonePh = inp.placeholder || phonePh; } continue; }
    if (/验证码|code|otp|sms/.test(meta) || inp.autocomplete === 'one-time-code') { if (!hasCode) { hasCode = true; codePh = inp.placeholder || codePh; } continue; }
    if (t === 'email' || /邮箱|email|mail|identifier|account/.test(meta)) { if (!hasEmail) { hasEmail = true; emailPh = inp.placeholder || emailPh; } continue; }
  }
  if (!hasAgree) {
    for (const cb of document.querySelectorAll('input[type="checkbox"]')) {
      const wrap = cb.closest('label, .ant-checkbox-wrapper, .arco-checkbox, .el-checkbox, div');
      if (!wrap || !isVisible(wrap)) continue;
      const txt = (wrap.innerText || '').trim();
      if (!txt || txt.length > 90) continue;
      if (/同意|协议|隐私|terms|agree|policy/i.test(txt) && !/human|robot|captcha|验证/i.test(txt)) {
        hasAgree = true;
        agreeChecked = Boolean(cb.checked);
        break;
      }
    }
  }
  if (!hasAgree) {
    for (const el of document.querySelectorAll('[role="checkbox"]')) {
      if (!isVisible(el)) continue;
      const wrap = el.closest('label, div, form');
      const txt = ((wrap && wrap.innerText) || el.getAttribute('aria-label') || '').trim();
      if (!txt || txt.length > 90) continue;
      if (/同意|协议|隐私|terms|agree|policy/i.test(txt) && !/human|robot|captcha|验证/i.test(txt)) {
        hasAgree = true;
        agreeChecked = el.getAttribute('aria-checked') === 'true';
        break;
      }
    }
  }

  // 3. Detect buttons
  const btns = Array.from(document.querySelectorAll('button, a, [role="button"], span, div')).filter((el) => {
    if (!isVisible(el)) return false;
    const txt = (el.innerText || '').trim();
    return txt.length > 0 && txt.length <= 28;
  });
  const findBtnText = (words) => {
    for (const w of (words || [])) {
      const wl = w.toLowerCase();
      for (const b of btns) {
        const t = (b.innerText || '').trim();
        if (t.toLowerCase().includes(wl)) return t;
      }
    }
    return '';
  };
  const sendCodeLabel = findBtnText(cfg.sendCodeBtnText || ['获取验证码', '发送验证码']);
  const qrSwitchLabel = findBtnText(cfg.qrSwitchText || ['扫码登录', '微信登录', '支付宝', '二维码']);
  const submitLabel = findBtnText(cfg.submitBtnText || ['登录', 'Continue', 'Sign in']);
  const createKeyLabel = findBtnText(cfg.createKeyBtnText || ['新建', '创建', 'Create API Key', 'Generate']);

  // 4. Detect QR code element bounding box
  let qrBox = null;
  for (const el of document.querySelectorAll('canvas, img, svg')) {
    if (!isVisible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 95 || r.width > 380 || r.height < 95 || r.height > 380) continue;
    const ratio = r.width / Math.max(1, r.height);
    if (ratio < 0.82 || ratio > 1.22) continue;
    const attrs = ((el.className && String(el.className)) || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('alt') || '') + ' ' + (el.getAttribute('src') || '') + ' ' + ((el.parentElement && el.parentElement.className && String(el.parentElement.className)) || '') + ' ' + ((el.closest('div, section') && el.closest('div, section').innerText) || '').slice(0, 140);
    const isCanvasQr = el.tagName === 'CANVAS' && /qr|扫码|微信|支付宝|淘宝|钉钉|login|code|扫一扫/i.test(attrs);
    const isImgQr = el.tagName === 'IMG' && (/qr|qrcode|wxlogin|alipay|scan|扫码|扫一扫|data:image\/png/i.test(attrs) && !/avatar|logo|icon|banner/i.test(attrs));
    const isSvgQr = el.tagName === 'SVG' && /qr|扫码|扫一扫/i.test(attrs);
    if (isCanvasQr || isImgQr || isSvgQr) {
      qrBox = { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
      break;
    }
  }

  // Same-tab clipboard capture helper for clicking "Copy Key" in the console
  try {
    if (!window.__tsClipHooked && navigator.clipboard && navigator.clipboard.writeText) {
      window.__tsClipHooked = true;
      const origWrite = navigator.clipboard.writeText.bind(navigator.clipboard);
      navigator.clipboard.writeText = (txt) => {
        try { window.__tsLastCopied = String(txt || ''); } catch {}
        return origWrite(txt);
      };
    }
  } catch {}

  // 5. Detect plaintext API key matching provider regex (never matches masked ****)
  let foundKey = '';
  if (cfg.keyRegex) {
    try {
      const re = new RegExp(cfg.keyRegex, 'g');
      const poolTexts = [];
      if (window.__tsLastCopied) poolTexts.push(String(window.__tsLastCopied));
      poolTexts.push(bodyText);
      for (const inp of document.querySelectorAll('input, textarea, code, pre')) {
        if (inp.value) poolTexts.push(String(inp.value));
        if (inp.textContent) poolTexts.push(String(inp.textContent));
      }
      for (const blob of poolTexts) {
        const matches = blob.match(re) || [];
        for (const m of matches) {
          if (m.includes('*') || m.includes('•') || m.includes('...')) continue;
          if (/^sk-tokenspring|^sk-free-cockpit|^sk-your|^sk-xxxx/i.test(m)) continue;
          foundKey = m;
          break;
        }
        if (foundKey) break;
      }
      if (foundKey && window.__tsLastCopied) window.__tsLastCopied = '';
    } catch {}
  }

  return {
    url,
    title,
    cssW: window.innerWidth || 0,
    captchaReason,
    hasPhone,
    phonePh,
    hasEmail,
    emailPh,
    hasCode,
    codePh,
    hasPass,
    hasAgree,
    agreeChecked,
    sendCodeLabel,
    qrSwitchLabel,
    submitLabel,
    createKeyLabel,
    qrBox,
    foundKey,
  };
}
"""

_FILL_INPUT_FN = r"""
(arg) => {
  const isVisible = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 4 && r.height > 4;
  };
  const setVal = (el, val) => {
    el.focus();
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(el, val);
    else el.value = val;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };

  for (const sel of (arg.selectors || [])) {
    const els = Array.from(document.querySelectorAll(sel)).filter((el) => {
      if (!isVisible(el)) return false;
      const meta = ((el.placeholder || '') + ' ' + (el.name || '') + ' ' + (el.id || '')).toLowerCase();
      if (arg.kind === 'phone' && /邀请码|invite|referral|promo/.test(meta)) return false;
      return true;
    });
    if (els.length) {
      if (arg.kind === 'code' && els.length >= 4 && els.length <= 8 && arg.value.length === els.length) {
        els.forEach((box, idx) => setVal(box, arg.value[idx]));
        return { ok: true, count: els.length, mode: 'split-otp' };
      }
      setVal(els[0], arg.value);
      return { ok: true, count: 1, mode: 'selector' };
    }
  }

  const inputs = Array.from(document.querySelectorAll('input')).filter(isVisible);
  const candidates = inputs.filter((inp) => {
    const t = (inp.type || 'text').toLowerCase();
    const meta = ((inp.placeholder || '') + ' ' + (inp.name || '') + ' ' + (inp.id || '') + ' ' + (inp.getAttribute('aria-label') || '') + ' ' + (inp.autocomplete || '')).toLowerCase();
    if (/邀请码|invite|referral|promo/.test(meta)) return false;
    if (arg.kind === 'phone') return t === 'tel' || /手机|phone|mobile/.test(meta);
    if (arg.kind === 'code') return /验证码|code|otp|sms/.test(meta) || inp.autocomplete === 'one-time-code' || inp.maxLength === 6 || inp.maxLength === 4;
    if (arg.kind === 'email') return t === 'email' || /邮箱|email|mail|identifier|account/.test(meta);
    if (arg.kind === 'password') return t === 'password';
    if (arg.kind === 'keyname') return t === 'text' && /名称|描述|备注|name|label|key/i.test(meta);
    return false;
  });

  if (candidates.length) {
    if (arg.kind === 'code' && candidates.length >= 4 && candidates.length <= 8 && arg.value.length === candidates.length) {
      candidates.forEach((box, idx) => setVal(box, arg.value[idx]));
      return { ok: true, count: candidates.length, mode: 'split-otp' };
    }
    setVal(candidates[0], arg.value);
    return { ok: true, count: 1, mode: 'heuristic' };
  }
  return { ok: false };
}
"""

_CLICK_TEXT_FN = r"""
(arg) => {
  const isVisible = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 4 && r.height > 4;
  };
  const words = (arg.texts || []).map((w) => String(w).toLowerCase());
  const pool = Array.from(document.querySelectorAll('button, a, [role="button"], [role="tab"], input[type="submit"], span, div')).filter((el) => {
    if (!isVisible(el)) return false;
    const txt = (el.innerText || el.value || '').trim();
    if (!txt || txt.length > 34) return false;
    const cls = ((el.className && String(el.className)) || '') + ' ' + (el.id || '');
    if (/captcha|turnstile|recaptcha|hcaptcha|geetest|yidun|baxia|slider|nc_/i.test(cls)) return false;
    if (el.closest && el.closest('.yidun_popup, .geetest_panel, .baxia-dialog, .nc-container')) return false;
    return true;
  });

  for (const w of words) {
    const hits = pool.filter((el) => (el.innerText || el.value || '').trim().toLowerCase().includes(w));
    hits.sort((a, b) => {
      const score = (e) => {
        const tag = e.tagName;
        const prio = (tag === 'BUTTON' || tag === 'A' || e.getAttribute('role') === 'button') ? 0 : 100;
        return prio + ((e.innerText || e.value || '').trim().length);
      };
      return score(a) - score(b);
    });
    if (hits.length) {
      const target = hits[0];
      target.scrollIntoView({ block: 'center', inline: 'center' });
      target.click();
      return { ok: true, clickedText: (target.innerText || target.value || '').trim() };
    }
  }
  return { ok: false };
}
"""

_GET_IFRAME_OFFSETS_FN = r"""
() => {
  const out = [];
  for (const fr of document.querySelectorAll('iframe')) {
    const r = fr.getBoundingClientRect();
    if (r.width > 40 && r.height > 40) {
      out.push({ src: fr.src || '', x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
    }
  }
  return out;
}
"""

_FIND_AGREE_XY_FN = r"""
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 4 && r.height > 4;
  };
  for (const cb of document.querySelectorAll('input[type="checkbox"]')) {
    const wrap = cb.closest('label, .ant-checkbox-wrapper, .arco-checkbox, .el-checkbox, div');
    if (!wrap || !isVisible(wrap)) continue;
    const ctx = (wrap.innerText || '').trim();
    if (ctx.length <= 100 && /同意|协议|隐私|terms|agree|policy/i.test(ctx) && !/human|robot|captcha|验证/i.test(ctx)) {
      if (cb.checked) return { found: true, alreadyChecked: true };
      const box = cb.closest('.ant-checkbox, .arco-checkbox-mask, .el-checkbox__input') || cb;
      const r = box.getBoundingClientRect();
      if (r.width >= 8 && r.height >= 8) {
        return { found: true, alreadyChecked: false, x: r.left + r.width / 2, y: r.top + r.height / 2 };
      }
    }
  }
  for (const btn of document.querySelectorAll('[role="checkbox"]')) {
    if (!isVisible(btn)) continue;
    const wrap = btn.closest('label, div, form');
    const ctx = ((wrap && wrap.innerText) || btn.getAttribute('aria-label') || '').trim();
    if (ctx.length <= 100 && /同意|协议|隐私|terms|agree|policy/i.test(ctx) && !/human|robot|captcha|验证/i.test(ctx)) {
      if (btn.getAttribute('aria-checked') === 'true') return { found: true, alreadyChecked: true };
      const r = btn.getBoundingClientRect();
      return { found: true, alreadyChecked: false, x: r.left + r.width / 2, y: r.top + r.height / 2 };
    }
  }
  return { found: false };
}
"""


def _tick_agreement_trusted(tab: CDPTabSession) -> bool:
    try:
        info = tab.eval_js(f"({_FIND_AGREE_XY_FN})()", await_promise=False, timeout=4.0)
        if isinstance(info, dict) and info.get("found") and not info.get("alreadyChecked") and info.get("x"):
            tab.click_xy(float(info["x"]), float(info["y"]))
            time.sleep(0.25)
            after = tab.eval_js(f"({_FIND_AGREE_XY_FN})()", await_promise=False, timeout=2.5)
            if isinstance(after, dict) and after.get("found") and not after.get("alreadyChecked"):
                tab.eval_js(
                    "(() => { for (const cb of document.querySelectorAll('input[type=\"checkbox\"]')) { const w = cb.closest('label,.ant-checkbox-wrapper,.arco-checkbox,.el-checkbox,div'); const t = ((w && w.innerText)||'').trim(); if (t.length<=100 && /同意|协议|隐私|terms|agree|policy/i.test(t) && !/human|robot|captcha|验证/i.test(t) && !cb.checked) { cb.click(); return true; } } return false; })()",
                    await_promise=False,
                    timeout=2.5,
                )
            return True
    except Exception:
        pass
    return False


def _append_log(sess: dict[str, Any], text: str) -> None:
    ts = time.strftime("%H:%M:%S")
    logs = sess.setdefault("logs", [])
    logs.append(f"{ts} {text}")
    if len(logs) > 25:
        del logs[:-25]


def _crop_qr_b64(jpeg_bytes: bytes, box: dict[str, int], css_w: float = 0.0) -> str:
    try:
        im = Image.open(io.BytesIO(jpeg_bytes))
        scale = (im.width / css_w) if css_w > 100 else 1.0
        pad = int(14 * scale)
        x1 = max(0, int(box["x"] * scale) - pad)
        y1 = max(0, int(box["y"] * scale) - pad)
        x2 = min(im.width, int((box["x"] + box["w"]) * scale) + pad)
        y2 = min(im.height, int((box["y"] + box["h"]) * scale) + pad)
        if x2 - x1 < 60 or y2 - y1 < 60:
            return ""
        crop = im.crop((x1, y1, x2, y2))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""


def _recipe_domains(recipe: dict[str, Any]) -> list[str]:
    doms: list[str] = []
    for k in ("keyUrl", "loginUrl"):
        u = str(recipe.get(k) or "")
        host = (urllib.parse.urlparse(u).hostname or "").lower()
        if not host:
            continue
        parts = host.split(".")
        root = ".".join(parts[-2:]) if len(parts) >= 2 else host
        if root not in doms:
            doms.append(root)
    return doms


def _capture_snapshot(sess: dict[str, Any], *, include_screenshot: bool = True) -> dict[str, Any]:
    tab: CDPTabSession = sess["tab"]
    recipe: dict[str, Any] = sess["recipe"]
    sel = recipe.get("selectors") or {}

    inspect_cfg = {
        "sendCodeBtnText": sel.get("sendCodeBtnText") or [],
        "qrSwitchText": sel.get("qrSwitchText") or [],
        "submitBtnText": sel.get("submitBtnText") or [],
        "createKeyBtnText": sel.get("createKeyBtnText") or [],
        "keyRegex": recipe.get("keyRegex") or "",
    }
    frame_results = tab.eval_in_all_frames(_INSPECT_FN, inspect_cfg)
    iframe_rects = []
    if len(frame_results) > 1:
        try:
            iframe_rects = tab.eval_js(f"({_GET_IFRAME_OFFSETS_FN})()", await_promise=False, timeout=1.5) or []
        except Exception:
            iframe_rects = []

    top_info = (frame_results[0].get("value") if frame_results else None) or {}
    current_url = str(top_info.get("url") or sess.get("currentUrl") or "")
    page_title = str(top_info.get("title") or "")

    merged = {
        "hasPhone": False,
        "phonePlaceholder": "",
        "hasEmail": False,
        "emailPlaceholder": "",
        "hasCode": False,
        "codePlaceholder": "",
        "hasPassword": False,
        "hasAgree": False,
        "agreeChecked": True,
        "sendCodeLabel": "",
        "qrSwitchLabel": "",
        "submitLabel": "",
        "createKeyLabel": "",
        "hasQrCode": False,
        "captchaDetected": False,
        "captchaReason": "",
    }
    qr_box_abs: dict[str, int] | None = None
    found_key = ""

    for fr in frame_results:
        v = fr.get("value")
        if not isinstance(v, dict):
            continue
        if v.get("captchaReason") and not merged["captchaDetected"]:
            merged["captchaDetected"] = True
            merged["captchaReason"] = str(v["captchaReason"])
        if v.get("hasPhone"):
            merged["hasPhone"] = True
            merged["phonePlaceholder"] = merged["phonePlaceholder"] or str(v.get("phonePh") or "")
        if v.get("hasEmail"):
            merged["hasEmail"] = True
            merged["emailPlaceholder"] = merged["emailPlaceholder"] or str(v.get("emailPh") or "")
        if v.get("hasCode"):
            merged["hasCode"] = True
            merged["codePlaceholder"] = merged["codePlaceholder"] or str(v.get("codePh") or "")
        if v.get("hasPass"):
            merged["hasPassword"] = True
        if v.get("hasAgree"):
            merged["hasAgree"] = True
            merged["agreeChecked"] = bool(v.get("agreeChecked"))
        for k_src, k_dst in (
            ("sendCodeLabel", "sendCodeLabel"),
            ("qrSwitchLabel", "qrSwitchLabel"),
            ("submitLabel", "submitLabel"),
            ("createKeyLabel", "createKeyLabel"),
        ):
            if v.get(k_src) and not merged[k_dst]:
                merged[k_dst] = str(v[k_src])
        if v.get("foundKey") and not found_key:
            found_key = str(v["foundKey"]).strip()
        if v.get("qrBox") and not qr_box_abs:
            qb = dict(v["qrBox"])
            if fr["frameId"] != "top" and fr.get("url"):
                for ir in iframe_rects:
                    if ir.get("src") and (fr["url"] in ir["src"] or ir["src"] in fr["url"]):
                        qb["x"] += int(ir.get("x") or 0)
                        qb["y"] += int(ir.get("y") or 0)
                        break
            qr_box_abs = qb
            merged["hasQrCode"] = True

    if found_key:
        sess["_capturedKey"] = found_key
        sess["capturedKeyMasked"] = pool_store.mask_secret(found_key)

    url_l = current_url.lower()
    login_pats = [str(p).lower() for p in (recipe.get("loginUrlPatterns") or [])]
    logged_pats = [str(p).lower() for p in (recipe.get("loggedInUrlPatterns") or [])]
    is_on_login = any(p in url_l for p in login_pats)
    is_on_console = any(p in url_l for p in logged_pats) and not is_on_login

    if sess.get("authorizedResult") and sess["authorizedResult"].get("ok"):
        stage = "authorized"
    elif merged["captchaDetected"]:
        stage = "captcha_required"
    elif sess.get("_capturedKey"):
        stage = "key_ready"
    elif is_on_console and not (merged["hasPhone"] or merged["hasCode"] or merged["hasQrCode"] or merged["hasEmail"] or (merged["submitLabel"] and not merged["createKeyLabel"])):
        stage = "logged_in"
    else:
        stage = "need_login"

    sess["currentUrl"] = current_url
    sess["pageTitle"] = page_title
    sess["stage"] = stage
    sess["detected"] = merged
    sess["updatedAt"] = pool_store.iso_now()

    screenshot_data_url = ""
    qr_data_url = ""
    vp_w, vp_h = VIEWPORT_W, VIEWPORT_H
    if include_screenshot:
        try:
            jpg = tab.screenshot_bytes(quality=72)
            screenshot_data_url = "data:image/jpeg;base64," + base64.b64encode(jpg).decode("ascii")
            try:
                im = Image.open(io.BytesIO(jpg))
                vp_w, vp_h = im.width, im.height
            except Exception:
                pass
            if qr_box_abs:
                css_w = float((top_info.get("cssW") or 0) or 0)
                qr_data_url = _crop_qr_b64(jpg, qr_box_abs, css_w=css_w)
        except Exception:
            prev_snap = sess.get("_lastSnap") or {}
            screenshot_data_url = str(prev_snap.get("screenshotDataUrl") or "")
            qr_data_url = str(prev_snap.get("qrDataUrl") or "")

    snap_obj = {
        "ok": True,
        "active": True,
        "sessionId": sess["sessionId"],
        "cdpMode": "current_chrome",
        "cdpBrowser": tab.browser.browser_name,
        "cdpPort": tab.browser.port,
        "cdpConnected": tab.browser.connected,
        "reusedExistingTab": not tab.owned_by_tokenspring,
        "providerId": recipe["providerId"],
        "providerName": recipe["name"],
        "badge": recipe.get("badge") or "",
        "preferredMode": recipe.get("preferredMode") or "sms",
        "supportedModes": recipe.get("supportedModes") or ["sms", "qr"],
        "tips": recipe.get("tips") or "",
        "keyHint": recipe.get("keyHint") or "",
        "keyUrl": recipe.get("keyUrl") or "",
        "stage": stage,
        "currentUrl": current_url,
        "pageTitle": page_title,
        "detected": merged,
        "capturedKeyMasked": sess.get("capturedKeyMasked") or "",
        "authorizedResult": sess.get("authorizedResult"),
        "autoClaimOnLogin": bool(sess.get("autoClaimOnLogin", True)),
        "queue": _public_queue(),
        "viewport": {"width": vp_w, "height": vp_h},
        "screenshotDataUrl": screenshot_data_url,
        "qrDataUrl": qr_data_url,
        "logs": list(sess.get("logs") or []),
        "updatedAt": sess["updatedAt"],
    }
    if include_screenshot or not sess.get("_lastSnap"):
        sess["_lastSnap"] = snap_obj
    return snap_obj


def list_cdp_providers() -> dict[str, Any]:
    recipes = load_recipes()
    disc = discover_current_chrome_cdp()
    connected = bool(_BROWSER_CLIENT and _BROWSER_CLIENT.connected)
    return {
        "ok": True,
        "cdpMode": "current_chrome",
        "cdpPort": disc.get("port") or 9222,
        "cdpBrowser": disc.get("browserName") or "Google Chrome",
        "cdpDetected": bool(disc.get("found")),
        "cdpConnected": connected,
        "connectingHint": _CONNECTING_HINT,
        "providers": [
            {
                "providerId": r["providerId"],
                "name": r["name"],
                "badge": r.get("badge") or "",
                "cnDirect": bool(r.get("cnDirect")),
                "preferredMode": r.get("preferredMode") or "sms",
                "supportedModes": r.get("supportedModes") or ["sms", "qr"],
                "tips": r.get("tips") or "",
                "keyHint": r.get("keyHint") or "",
            }
            for r in recipes
            if not r.get("retiredFree") and not pool_store.is_retired_or_paid_provider(str(r.get("providerId") or ""))
        ],
    }


def connect_current_browser() -> dict[str, Any]:
    """Explicitly establish the one-time Browser-level CDP connection to the user's current Chrome."""
    with _ENGINE_LOCK:
        browser, err = ensure_current_browser_cdp(handshake_timeout=35.0)
        if not browser:
            return {"ok": False, "error": err, "cdpConnected": False}
        tabs = browser.get_page_targets()
        return {
            "ok": True,
            "cdpConnected": True,
            "cdpBrowser": browser.browser_name,
            "cdpPort": browser.port,
            "openTabCount": len(tabs),
            "tabs": [{"targetId": t.get("targetId"), "title": t.get("title"), "url": t.get("url")} for t in tabs[:15]],
        }


def start_session(
    provider_id: str,
    *,
    mode: str = "",
    auto_claim_on_login: bool = True,
    auto_agree: bool = True,
    default_phone: str = "",
) -> dict[str, Any]:
    global _ACTIVE_SESSION
    recipe = get_recipe(provider_id)
    if not recipe:
        return {"ok": False, "error": f"暂不支持该厂商的 CDP 自动领 Key：{provider_id}"}

    with _ENGINE_LOCK:
        browser, err = ensure_current_browser_cdp(handshake_timeout=35.0)
        if not browser:
            return {"ok": False, "error": err}

        # Cleanly detach previous session (closing tab ONLY if TokenSpring opened it!)
        if _ACTIVE_SESSION:
            try:
                _ACTIVE_SESSION["tab"].detach_and_cleanup()
            except Exception:
                pass
            _ACTIVE_SESSION = None

        target_url = str(recipe.get("keyUrl") or recipe.get("loginUrl") or "")
        key_base = target_url.split("#")[0].rstrip("/").lower()
        login_pats = [str(p).lower() for p in (recipe.get("loginUrlPatterns") or [])]
        doms = _recipe_domains(recipe)
        reused = False
        tid = ""
        tokenspring_tid = ""
        try:
            open_pages = browser.get_page_targets()
            for t in open_pages:
                tu = str(t.get("url") or "").lower()
                if "127.0.0.1:8789" in tu or "localhost:8789" in tu:
                    tokenspring_tid = str(t.get("targetId") or "")
                # Only reuse an existing tab if it is ALREADY on the provider's API-key page or login page
                # (never hijack the user's homepage or billing browsing tabs!)
                if not tid and any(d in tu for d in doms):
                    if (key_base and key_base in tu) or any(lp in tu for lp in login_pats):
                        tid = str(t.get("targetId") or "")
                        reused = True
            if not tid:
                tid = browser.create_target(target_url, background=False)
                reused = False
            if not tid:
                return {"ok": False, "error": "无法在当前 Chrome 中打开目标标签页"}
            cdp_sid = browser.attach_target(tid)
            tab = CDPTabSession(browser, tid, cdp_sid, owned_by_tokenspring=not reused)
        except Exception as exc:
            return {"ok": False, "error": f"附着当前 Chrome 标签页失败：{exc}"}

        sess: dict[str, Any] = {
            "sessionId": f"cdp_{uuid.uuid4().hex[:10]}",
            "targetId": tid,
            "tokenspringTargetId": tokenspring_tid,
            "tab": tab,
            "recipe": recipe,
            "logs": [],
            "_capturedKey": "",
            "capturedKeyMasked": "",
            "authorizedResult": None,
            "autoClaimOnLogin": bool(auto_claim_on_login),
            "autoAgree": bool(auto_agree),
            "_autoClaimTried": False,
        }
        if reused:
            _append_log(sess, f"已直接复用你当前 Chrome 里已打开的 {recipe['name']} 页面（:{browser.port}）")
        else:
            _append_log(sess, f"已在你当前 Chrome 中打开 {recipe['name']} 密钥/登录页（:{browser.port}，复用现有登录态）")
        _ACTIVE_SESSION = sess

        # Brief settle wait for redirect / initial render & GPU paint, then return focus to TokenSpring tab for true 1-page UX!
        time.sleep(1.2 if reused else 2.4)

        if mode == "qr":
            try:
                sel = recipe.get("selectors") or {}
                res_qr = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("qrSwitchText") or ["扫码登录", "微信登录", "二维码"]})
                if any((x.get("value") or {}).get("ok") for x in res_qr):
                    _append_log(sess, "已切换至扫码登录页")
                    time.sleep(0.9)
            except Exception:
                pass

        if auto_agree:
            _tick_agreement_trusted(tab)

        # Auto-prefill unified default phone across any provider with a phone input (transient RAM only, never saved to disk)
        clean_phone = (default_phone or "").strip()
        if clean_phone:
            try:
                sel = recipe.get("selectors") or {}
                r_ph = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "phone", "value": clean_phone, "selectors": sel.get("phoneInput") or []})
                if any((x.get("value") or {}).get("ok") for x in r_ph):
                    _append_log(sess, f"已自动预填统一手机号（尾号 {clean_phone[-4:] if len(clean_phone) >= 4 else '****'}），直接点「发验证码」即可")
            except Exception:
                pass

        try:
            snap = _capture_snapshot(sess, include_screenshot=True)
            # Switch user's Chrome tab back to TokenSpring (:8789) so they stay seamlessly on ONE page!
            if not reused and tokenspring_tid and tokenspring_tid != tid:
                try:
                    browser.activate_target(tokenspring_tid)
                except Exception:
                    pass
            if sess["autoClaimOnLogin"] and snap.get("stage") in ("logged_in", "key_ready") and not sess["_autoClaimTried"]:
                sess["_autoClaimTried"] = True
                _append_log(sess, "检测到当前 Chrome 已处于登录状态，自动直连提取 Key 并入池…")
                claimed = _claim_and_authorize_unlocked(auto_create=True)
                claimed["autoClaimed"] = True
                return claimed
            return snap
        except Exception as exc:
            return {"ok": False, "error": f"抓取当前标签页状态失败：{exc}"}


def get_session_snapshot(*, include_screenshot: bool = True) -> dict[str, Any]:
    acquired = _ENGINE_LOCK.acquire(blocking=False)
    disc = discover_current_chrome_cdp()
    connected = bool(_BROWSER_CLIENT and _BROWSER_CLIENT.connected)
    if not acquired:
        sess = _ACTIVE_SESSION
        if sess and isinstance(sess.get("_lastSnap"), dict):
            out = dict(sess["_lastSnap"])
            out["queue"] = _public_queue()
            out["connectingHint"] = _CONNECTING_HINT
            return out
        return {
            "ok": True,
            "active": bool(sess),
            "busy": True,
            "cdpMode": "current_chrome",
            "cdpPort": disc.get("port") or 9222,
            "cdpBrowser": disc.get("browserName") or "Google Chrome",
            "cdpDetected": bool(disc.get("found")),
            "cdpConnected": connected,
            "connectingHint": _CONNECTING_HINT,
            "queue": _public_queue(),
        }
    try:
        if not _ACTIVE_SESSION:
            return {
                "ok": True,
                "active": False,
                "cdpMode": "current_chrome",
                "cdpPort": disc.get("port") or 9222,
                "cdpBrowser": disc.get("browserName") or "Google Chrome",
                "cdpDetected": bool(disc.get("found")),
                "cdpConnected": connected,
                "connectingHint": _CONNECTING_HINT,
                "queue": _public_queue(),
            }
        try:
            sess = _ACTIVE_SESSION
            snap = _capture_snapshot(sess, include_screenshot=include_screenshot)
            if sess.get("autoClaimOnLogin", True) and snap.get("stage") in ("logged_in", "key_ready") and not sess.get("_autoClaimTried"):
                sess["_autoClaimTried"] = True
                _append_log(sess, "检测到登录已完成，自动进入密钥页直连提取并核验余额…")
                claimed = _claim_and_authorize_unlocked(auto_create=True)
                claimed["autoClaimed"] = True
                return claimed
            return snap
        except Exception as exc:
            return {"ok": False, "active": False, "error": f"当前 Chrome CDP 会话断开：{exc}", "queue": _public_queue()}
    finally:
        _ENGINE_LOCK.release()


def set_session_options(
    *,
    auto_claim_on_login: bool | None = None,
    auto_agree: bool | None = None,
    default_phone: str | None = None,
) -> dict[str, Any]:
    with _ENGINE_LOCK:
        if _ACTIVE_SESSION:
            if auto_claim_on_login is not None:
                _ACTIVE_SESSION["autoClaimOnLogin"] = bool(auto_claim_on_login)
                if auto_claim_on_login:
                    _ACTIVE_SESSION["_autoClaimTried"] = False
            if auto_agree is not None:
                _ACTIVE_SESSION["autoAgree"] = bool(auto_agree)
        if _BATCH_QUEUE:
            if auto_claim_on_login is not None:
                _BATCH_QUEUE["autoClaimOnLogin"] = bool(auto_claim_on_login)
            if auto_agree is not None:
                _BATCH_QUEUE["autoAgree"] = bool(auto_agree)
            if default_phone is not None:
                _BATCH_QUEUE["_defaultPhone"] = str(default_phone).strip()
        return {"ok": True, "queue": _public_queue()}


def stop_session() -> dict[str, Any]:
    global _ACTIVE_SESSION
    with _ENGINE_LOCK:
        if _ACTIVE_SESSION:
            _ACTIVE_SESSION["_capturedKey"] = ""
            try:
                _ACTIVE_SESSION["tab"].detach_and_cleanup()
            except Exception:
                pass
            _ACTIVE_SESSION = None
    return {"ok": True, "active": False, "cdpConnected": bool(_BROWSER_CLIENT and _BROWSER_CLIENT.connected)}


def focus_browser() -> dict[str, Any]:
    with _ENGINE_LOCK:
        if not _ACTIVE_SESSION:
            return {"ok": False, "error": "当前没有打开的 CDP 会话"}
        try:
            tab: CDPTabSession = _ACTIVE_SESSION["tab"]
            tab.browser.activate_target(tab.target_id)
            tab.send("Page.bringToFront", timeout=2.5)
            subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to activate'], timeout=3, check=False)
            _append_log(_ACTIVE_SESSION, "已切到当前 Chrome 中的对应标签页")
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def start_batch_queue(
    provider_ids: list[str],
    *,
    auto_claim_on_login: bool = True,
    auto_agree: bool = True,
    default_phone: str = "",
) -> dict[str, Any]:
    global _BATCH_QUEUE
    clean_ids: list[str] = []
    seen: set[str] = set()
    for pid in provider_ids or []:
        p = str(pid or "").strip()
        if p and p not in seen and get_recipe(p):
            seen.add(p)
            clean_ids.append(p)
    if not clean_ids:
        return {"ok": False, "error": "请先勾选至少一家支持同页直连的免费平台"}

    try:
        pool_store.auto_import_local_keys(initial_boot=False)
    except Exception:
        pass

    live_by_pid: dict[str, dict[str, Any]] = {}
    for a in pool_store.list_accounts_ui():
        bal = a.get("balanceInfo") or {}
        if a.get("enabled") and (a.get("effectiveStatus") == "healthy" or bal.get("isFreeAvailable")):
            live_by_pid[a["providerId"]] = a

    items: list[dict[str, Any]] = []
    for pid in clean_ids:
        rec = get_recipe(pid) or {"name": pid}
        if pid in live_by_pid:
            a = live_by_pid[pid]
            hl = (a.get("balanceInfo") or {}).get("headline") or "已连通可用"
            items.append({"providerId": pid, "name": rec["name"], "status": "done", "message": "本机已授权直连", "balanceHeadline": hl})
        else:
            items.append({"providerId": pid, "name": rec["name"], "status": "pending", "message": "排队中", "balanceHeadline": ""})

    with _ENGINE_LOCK:
        _BATCH_QUEUE = {
            "active": True,
            "autoClaimOnLogin": bool(auto_claim_on_login),
            "autoAgree": bool(auto_agree),
            "_defaultPhone": (default_phone or "").strip(),
            "currentIndex": 0,
            "items": items,
        }

    return advance_queue(skip_current=False)


def advance_queue(*, skip_current: bool = False, default_phone: str | None = None) -> dict[str, Any]:
    global _BATCH_QUEUE
    if not _BATCH_QUEUE:
        return {"ok": False, "error": "当前没有进行中的批量授权队列"}

    if default_phone is not None:
        _BATCH_QUEUE["_defaultPhone"] = str(default_phone).strip()

    if skip_current and _ACTIVE_SESSION:
        cur_pid = _ACTIVE_SESSION["recipe"]["providerId"]
        _update_queue_item(cur_pid, "skipped", message="已跳过")

    items = _BATCH_QUEUE.get("items") or []
    auto_claim = bool(_BATCH_QUEUE.get("autoClaimOnLogin", True))
    auto_agree = bool(_BATCH_QUEUE.get("autoAgree", True))
    saved_phone = str(_BATCH_QUEUE.get("_defaultPhone") or "")

    while True:
        next_idx = next((i for i, it in enumerate(items) if it.get("status") == "pending"), None)
        if next_idx is None:
            _BATCH_QUEUE["active"] = False
            stop_session()
            done_cnt = sum(1 for x in items if x.get("status") == "done")
            return {
                "ok": True,
                "active": False,
                "queueCompleted": True,
                "queue": _public_queue(),
                "accounts": pool_store.list_accounts_ui(),
                "summary": pool_store.compute_pool_summary(),
                "agentManifest": balance_checker.build_agent_manifest(),
                "claimMessage": f"批量直连授权完成：共成功入池 {done_cnt}/{len(items)} 家",
            }

        _BATCH_QUEUE["currentIndex"] = next_idx
        item = items[next_idx]
        pid = item["providerId"]
        item["status"] = "active"
        item["message"] = "正在连接官网…"

        res = start_session(pid, auto_claim_on_login=auto_claim, auto_agree=auto_agree, default_phone=saved_phone)
        if not res.get("ok"):
            # If Chrome remote debugging permission hasn't been granted yet, stop & report cleanly instead of burning the queue
            err_msg = str(res.get("error") or "")
            item["status"] = "pending"
            item["message"] = "等待连接当前 Chrome CDP"
            res["queue"] = _public_queue()
            return res

        if res.get("stage") == "authorized" and (res.get("authorizedResult") or {}).get("ok"):
            hl = (res.get("authorizedResult") or {}).get("balanceHeadline") or "已入池"
            item["status"] = "done"
            item["message"] = "已自动直连入池"
            item["balanceHeadline"] = hl
            continue

        item["message"] = "等待人机验证" if res.get("stage") == "captcha_required" else "等待本页登录"
        res["queue"] = _public_queue()
        return res


def stop_queue() -> dict[str, Any]:
    global _BATCH_QUEUE
    with _ENGINE_LOCK:
        _BATCH_QUEUE = None
    stop_session()
    return {"ok": True, "active": False, "queue": None}


def perform_action(payload: dict[str, Any]) -> dict[str, Any]:
    with _ENGINE_LOCK:
        if not _ACTIVE_SESSION:
            return {"ok": False, "error": "请先选择一家平台连接当前 Chrome CDP"}
        try:
            return _perform_action_unlocked(payload)
        except Exception as exc:
            return {"ok": False, "error": f"页面操作超时或连接断开：{exc}"}


def _perform_action_unlocked(payload: dict[str, Any]) -> dict[str, Any]:
    sess = _ACTIVE_SESSION
    assert sess is not None
    tab: CDPTabSession = sess["tab"]
    recipe: dict[str, Any] = sess["recipe"]
    sel = recipe.get("selectors") or {}
    action = str(payload.get("action") or "").strip()
    check_agree = bool(payload.get("autoAgree", True))

    if action == "fill_phone":
        phone = str(payload.get("phone") or "").strip()
        if not phone:
            return {"ok": False, "error": "请先输入手机号"}
        if check_agree:
            _tick_agreement_trusted(tab)
        res = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "phone", "value": phone, "selectors": sel.get("phoneInput") or []})
        if not any((x.get("value") or {}).get("ok") for x in res):
            return {"ok": False, "error": "当前页面未找到手机号输入框，可先在右侧预览图里点一下「手机登录」标签再试"}
        _append_log(sess, f"已填入手机号（尾号 {phone[-4:] if len(phone) >= 4 else '****'}）")
        if payload.get("alsoSendCode"):
            time.sleep(0.35)
            r2 = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("sendCodeBtnText") or ["获取验证码", "发送验证码"]})
            hit2 = next(((x.get("value") or {}).get("clickedText") for x in r2 if (x.get("value") or {}).get("ok")), "")
            if hit2:
                _append_log(sess, f"已点击「{hit2}」，请留意短信或官网图形验证")
            else:
                _append_log(sess, "未自动匹配到「获取验证码」按钮，可直接点右侧画面里的按钮")
            time.sleep(1.3)
        else:
            time.sleep(0.4)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "send_code":
        if check_agree:
            _tick_agreement_trusted(tab)
        r2 = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("sendCodeBtnText") or ["获取验证码", "发送验证码"]})
        hit2 = next(((x.get("value") or {}).get("clickedText") for x in r2 if (x.get("value") or {}).get("ok")), "")
        if not hit2:
            return {"ok": False, "error": "未找到「获取验证码」按钮，请直接在右侧预览图上点击对应按钮"}
        _append_log(sess, f"已触发「{hit2}」")
        time.sleep(1.3)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "fill_code":
        code = str(payload.get("code") or "").strip()
        if not code:
            return {"ok": False, "error": "请先输入收到的验证码"}
        if check_agree:
            _tick_agreement_trusted(tab)
        res = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "code", "value": code, "selectors": sel.get("codeInput") or []})
        if not any((x.get("value") or {}).get("ok") for x in res):
            return {"ok": False, "error": "当前页面未找到验证码输入框，请先点右侧预览图中的验证码框，再使用底部快捷输入"}
        _append_log(sess, "已填入验证码")
        if payload.get("alsoSubmit", True):
            time.sleep(0.35)
            r2 = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("submitBtnText") or ["登录", "立即登录", "登录/注册", "Continue", "Sign in", "Verify"]})
            hit2 = next(((x.get("value") or {}).get("clickedText") for x in r2 if (x.get("value") or {}).get("ok")), "")
            if hit2:
                _append_log(sess, f"已点击「{hit2}」，等待官网完成登录跳转…")
            else:
                tab.press_key("Enter")
                _append_log(sess, "已按回车提交验证码…")
            time.sleep(2.4)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "fill_email":
        email = str(payload.get("email") or "").strip()
        pwd = str(payload.get("password") or "")
        if not email:
            return {"ok": False, "error": "请先输入邮箱地址"}
        if check_agree:
            _tick_agreement_trusted(tab)
        r1 = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "email", "value": email, "selectors": sel.get("emailInput") or []})
        if not any((x.get("value") or {}).get("ok") for x in r1):
            return {"ok": False, "error": "当前页面未找到邮箱输入框，可先在右侧预览图点击对应输入框"}
        _append_log(sess, f"已填入邮箱（{email[:2]}***）")
        if pwd:
            tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "password", "value": pwd, "selectors": ["input[type='password']"]})
            _append_log(sess, "已填入密码")
        if payload.get("alsoSubmit", True):
            time.sleep(0.35)
            r2 = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("submitBtnText") or ["Continue", "Next", "Sign in", "登录", "下一步"]})
            hit2 = next(((x.get("value") or {}).get("clickedText") for x in r2 if (x.get("value") or {}).get("ok")), "")
            if hit2:
                _append_log(sess, f"已点击「{hit2}」")
            else:
                tab.press_key("Enter")
            time.sleep(2.0)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "switch_qr":
        r = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("qrSwitchText") or ["扫码登录", "微信登录", "支付宝", "二维码"]})
        hit = next(((x.get("value") or {}).get("clickedText") for x in r if (x.get("value") or {}).get("ok")), "")
        if hit:
            _append_log(sess, f"已切换至「{hit}」")
        else:
            _append_log(sess, "未匹配到扫码切换文字，可直接点右侧登录框右上角的二维码小图标")
        time.sleep(1.1)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "click_xy":
        rx = float(payload.get("rx") or 0.5)
        ry = float(payload.get("ry") or 0.5)
        css_dims = tab.eval_js("({w: window.innerWidth || 1100, h: window.innerHeight || 740})", await_promise=False, timeout=2.0) or {}
        x = rx * float(css_dims.get("w") or VIEWPORT_W)
        y = ry * float(css_dims.get("h") or VIEWPORT_H)
        tab.click_xy(x, y)
        _append_log(sess, f"已在预览画面点击 ({int(x)}, {int(y)})")
        time.sleep(0.7)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "type_text":
        txt = str(payload.get("text") or "")
        if txt:
            tab.insert_text(txt)
            _append_log(sess, "已向页面当前焦点发送输入内容")
        if payload.get("pressEnter"):
            tab.press_key("Enter")
        time.sleep(0.6)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "press_key":
        tab.press_key(str(payload.get("key") or "Enter"))
        time.sleep(0.5)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "scroll":
        tab.scroll(int(payload.get("dy") or 360))
        time.sleep(0.35)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "tick_agree":
        clicked = _tick_agreement_trusted(tab)
        _append_log(sess, "已勾选官网服务协议" if clicked else "官网协议已处于勾选状态或当前页无协议框")
        time.sleep(0.45)
        return _capture_snapshot(sess, include_screenshot=True)

    if action == "goto_keys":
        kurl = str(recipe.get("keyUrl") or recipe.get("loginUrl") or "")
        tab.navigate(kurl)
        _append_log(sess, f"正在前往 {recipe['name']} 的 API 密钥管理页…")
        time.sleep(2.2)
        return _capture_snapshot(sess, include_screenshot=True)

    return {"ok": False, "error": f"不支持的动作：{action}"}


def claim_and_authorize_key(*, auto_create: bool = True) -> dict[str, Any]:
    with _ENGINE_LOCK:
        if not _ACTIVE_SESSION:
            return {"ok": False, "error": "当前没有活动的 CDP 会话"}
        try:
            return _claim_and_authorize_unlocked(auto_create=auto_create)
        except Exception as exc:
            return {"ok": False, "error": f"提取密钥时页面连接异常：{exc}"}


def _claim_and_authorize_unlocked(*, auto_create: bool = True) -> dict[str, Any]:
    sess = _ACTIVE_SESSION
    assert sess is not None
    tab: CDPTabSession = sess["tab"]
    recipe: dict[str, Any] = sess["recipe"]
    sel = recipe.get("selectors") or {}

    snap = _capture_snapshot(sess, include_screenshot=False)
    if snap.get("stage") == "captcha_required":
        return _capture_snapshot(sess, include_screenshot=True)

    kurl = str(recipe.get("keyUrl") or "")
    cur_url = str(snap.get("currentUrl") or "")
    if not sess.get("_capturedKey") and kurl and kurl.split("#")[0].rstrip("/") not in cur_url:
        tab.navigate(kurl)
        _append_log(sess, "已跳转至 API 密钥管理页，检查登录状态与现有密钥…")
        time.sleep(2.4)
        snap = _capture_snapshot(sess, include_screenshot=False)
        if snap.get("stage") == "captcha_required":
            return _capture_snapshot(sess, include_screenshot=True)

    if not sess.get("_capturedKey") and auto_create and snap.get("stage") != "need_login":
        r_create = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("createKeyBtnText") or ["新建 API 密钥", "创建 API Key", "Create API Key", "Create Key", "Generate API Key"]})
        hit_c = next(((x.get("value") or {}).get("clickedText") for x in r_create if (x.get("value") or {}).get("ok")), "")
        if hit_c:
            _append_log(sess, f"已点击「{hit_c}」，准备创建算力泉专属密钥…")
            time.sleep(1.0)
            key_label = f"tokenspring-{time.strftime('%m%d')}"
            tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "keyname", "value": key_label, "selectors": sel.get("keyNameInput") or []})
            time.sleep(0.3)
            r_ok = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("confirmCreateBtnText") or ["确定", "确认", "新建密钥", "Create", "Save", "Submit", "Generate"]})
            hit_ok = next(((x.get("value") or {}).get("clickedText") for x in r_ok if (x.get("value") or {}).get("ok")), "")
            if hit_ok:
                _append_log(sess, f"已确认「{hit_ok}」，正在读取生成的密钥…")
            time.sleep(2.0)
            snap = _capture_snapshot(sess, include_screenshot=False)

    captured = str(sess.get("_capturedKey") or "").strip()
    if not captured:
        _append_log(sess, "暂未自动捕获到明文密钥：可在右侧画面或切到当前 Chrome 标签页点「新建/复制」后再点提取")
        out = _capture_snapshot(sess, include_screenshot=True)
        out["claimMessage"] = "暂未自动捕获到明文密钥（可能需先完成登录，或点击「新建/复制密钥」后再点一次提取）。"
        return out

    _append_log(sess, f"已安全捕获密钥（{pool_store.mask_secret(captured)}），正在自动入池并核验真实余额…")
    auth_res = balance_checker.quick_authorize({"providerId": recipe["providerId"], "apiKey": captured})
    sess["_capturedKey"] = ""
    r0 = (auth_res.get("results") or [{}])[0]
    sess["authorizedResult"] = {
        "ok": bool(r0.get("ok")),
        "providerId": recipe["providerId"],
        "providerName": recipe["name"],
        "balanceHeadline": r0.get("balanceHeadline") or "",
        "detail": r0.get("detail") or r0.get("error") or "",
        "latencyMs": r0.get("latencyMs") or 0,
    }
    if r0.get("ok"):
        _append_log(sess, f"✓ 自动领 Key 并入池成功！真实余额：{r0.get('balanceHeadline')}")
        _update_queue_item(recipe["providerId"], "done", message="已自动入池", balance_headline=str(r0.get("balanceHeadline") or ""))
    else:
        _append_log(sess, f"已保存密钥，但探活提示：{r0.get('detail') or r0.get('error')}")
        _update_queue_item(recipe["providerId"], "done", message="已保存密钥", balance_headline=str(r0.get("detail") or r0.get("error") or ""))

    out = _capture_snapshot(sess, include_screenshot=True)
    out["queue"] = _public_queue()
    out["accounts"] = auth_res.get("accounts")
    out["summary"] = auth_res.get("summary")
    out["agentManifest"] = balance_checker.build_agent_manifest()
    out["claimMessage"] = (
        f"自动领 Key 并入池成功：{r0.get('balanceHeadline')}"
        if r0.get("ok")
        else f"已提取密钥并保存：{r0.get('detail') or r0.get('error')}"
    )
    return out


# =============================================================================
# Ultra-Simple Multi-Provider Concurrent Flow (1 Phone -> Per-Provider Code Rows)
# =============================================================================

def _claim_for_session(sess: dict[str, Any], *, auto_create: bool = True) -> dict[str, Any]:
    """Claim & authorize API key for a specific flattened CDP session without relying on _ACTIVE_SESSION."""
    tab: CDPTabSession = sess["tab"]
    recipe: dict[str, Any] = sess["recipe"]
    sel = recipe.get("selectors") or {}

    snap = _capture_snapshot(sess, include_screenshot=False)
    if snap.get("stage") == "captcha_required":
        return snap

    kurl = str(recipe.get("keyUrl") or "")
    cur_url = str(snap.get("currentUrl") or "")
    if not sess.get("_capturedKey") and kurl and kurl.split("#")[0].rstrip("/") not in cur_url:
        tab.navigate(kurl)
        _append_log(sess, "已跳转至 API 密钥页，正在自动读取/创建密钥…")
        time.sleep(2.2)
        snap = _capture_snapshot(sess, include_screenshot=False)
        if snap.get("stage") == "captcha_required":
            return snap

    if not sess.get("_capturedKey") and auto_create and snap.get("stage") != "need_login":
        r_create = tab.eval_in_all_frames(
            _CLICK_TEXT_FN,
            {"texts": sel.get("createKeyBtnText") or ["新建 API 密钥", "创建 API Key", "Create API Key", "Create Key", "Generate API Key"]},
        )
        hit_c = next(((x.get("value") or {}).get("clickedText") for x in r_create if (x.get("value") or {}).get("ok")), "")
        if hit_c:
            _append_log(sess, f"已点击「{hit_c}」创建算力泉密钥…")
            time.sleep(1.0)
            key_label = f"tokenspring-{time.strftime('%m%d')}"
            tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "keyname", "value": key_label, "selectors": sel.get("keyNameInput") or []})
            time.sleep(0.3)
            tab.eval_in_all_frames(
                _CLICK_TEXT_FN,
                {"texts": sel.get("confirmCreateBtnText") or ["确定", "确认", "新建密钥", "Create", "Save", "Submit", "Generate"]},
            )
            time.sleep(1.8)
            snap = _capture_snapshot(sess, include_screenshot=False)

    captured = str(sess.get("_capturedKey") or "").strip()
    if not captured:
        sess["statusHint"] = "已登录，点「领 Key」或在标签页点复制密钥即可自动入池"
        return _capture_snapshot(sess, include_screenshot=False)

    auth_res = balance_checker.quick_authorize({"providerId": recipe["providerId"], "apiKey": captured})
    sess["_capturedKey"] = ""
    r0 = (auth_res.get("results") or [{}])[0]
    sess["authorizedResult"] = {
        "ok": bool(r0.get("ok")),
        "providerId": recipe["providerId"],
        "providerName": recipe["name"],
        "balanceHeadline": r0.get("balanceHeadline") or "",
        "detail": r0.get("detail") or r0.get("error") or "",
        "latencyMs": r0.get("latencyMs") or 0,
    }
    sess["statusHint"] = (
        f"已自动领 Key 入池 · {r0.get('balanceHeadline')}"
        if r0.get("ok")
        else f"已保存密钥 · {r0.get('detail') or r0.get('error')}"
    )
    out = _capture_snapshot(sess, include_screenshot=False)
    out["accounts"] = auth_res.get("accounts")
    out["summary"] = auth_res.get("summary")
    out["agentManifest"] = balance_checker.build_agent_manifest()
    return out


def _serialize_multi_row(pid: str, sess: dict[str, Any] | None = None, *, include_shot: bool = False) -> dict[str, Any]:
    if sess is None:
        return dict(_MULTI_RESULTS.get(pid) or {"providerId": pid, "stage": "idle"})
    recipe = sess["recipe"]
    det = sess.get("detected") or {}
    stage = str(sess.get("stage") or "need_login")
    last = sess.get("_lastSnap") or {}
    hint = str(sess.get("statusHint") or "")
    if not hint:
        if stage == "authorized":
            hint = f"已自动入池 · {(sess.get('authorizedResult') or {}).get('balanceHeadline') or '可用'}"
        elif stage == "captcha_required":
            hint = str(det.get("captchaReason") or "官网弹出人机/滑块验证，点「去过验证」手动完成")
        elif stage == "logged_in":
            hint = "已登录，点「自动领 Key」即可入池"
        elif sess.get("smsSent"):
            hint = "验证码已触发，收到短信后直接填入左侧"
        elif sess.get("phonePrefilled"):
            hint = "手机号与协议已自动填好，点「发验证码」"
        elif det.get("hasQrCode"):
            hint = "请用手机扫二维码登录（登录后自动领 Key）"
        else:
            hint = "等待本页发验证码或扫码登录"

    return {
        "providerId": pid,
        "providerName": recipe["name"],
        "badge": recipe.get("badge") or "",
        "cnDirect": bool(recipe.get("cnDirect")),
        "preferredMode": recipe.get("preferredMode") or "sms",
        "supportedModes": recipe.get("supportedModes") or ["sms", "qr"],
        "stage": stage,
        "statusHint": hint,
        "currentUrl": sess.get("currentUrl") or "",
        "phonePrefilled": bool(sess.get("phonePrefilled")),
        "smsSent": bool(sess.get("smsSent")),
        "hasPhone": bool(det.get("hasPhone")),
        "hasCode": bool(det.get("hasCode")),
        "hasQrCode": bool(det.get("hasQrCode")),
        "captchaDetected": bool(det.get("captchaDetected")),
        "captchaReason": str(det.get("captchaReason") or ""),
        "qrDataUrl": str(last.get("qrDataUrl") or ""),
        "screenshotDataUrl": str(last.get("screenshotDataUrl") or "") if include_shot else "",
        "authorizedResult": sess.get("authorizedResult"),
        "capturedKeyMasked": sess.get("capturedKeyMasked") or "",
        "updatedAt": sess.get("updatedAt") or pool_store.iso_now(),
    }


def _find_tokenspring_tid(browser: CDPBrowserClient) -> str:
    try:
        for t in browser.get_page_targets():
            tu = str(t.get("url") or "").lower()
            if "127.0.0.1:8789" in tu or "localhost:8789" in tu:
                return str(t.get("targetId") or "")
    except Exception:
        pass
    return ""


def multi_prepare(
    provider_ids: list[str],
    phone: str = "",
    *,
    auto_send_code: bool = True,
    auto_agree: bool = True,
    keep_existing: bool = False,
) -> dict[str, Any]:
    """Open tabs in current Chrome (:9222) for all checked providers, prefill unified phone, optionally send SMS codes, and auto-claim any already-logged-in provider."""
    clean_ids: list[str] = []
    seen: set[str] = set()
    for pid in provider_ids or []:
        p = str(pid or "").strip()
        if p and p not in seen and get_recipe(p):
            seen.add(p)
            clean_ids.append(p)
    if not clean_ids:
        return {"ok": False, "error": "请先勾选至少一家免费平台"}

    clean_phone = (phone or "").strip()

    with _ENGINE_LOCK:
        browser, err = ensure_current_browser_cdp(handshake_timeout=35.0)
        if not browser:
            return {"ok": False, "error": err}

        ts_tid = _find_tokenspring_tid(browser)
        try:
            pool_store.auto_import_local_keys(initial_boot=False)
        except Exception:
            pass

        live_by_pid: dict[str, dict[str, Any]] = {}
        for a in pool_store.list_accounts_ui():
            bal = a.get("balanceInfo") or {}
            if a.get("enabled") and (a.get("effectiveStatus") == "healthy" or bal.get("isFreeAvailable")):
                live_by_pid[a["providerId"]] = a

        # Close any previous multi sessions not in the new list (unless adding/refreshing a single row)
        if not keep_existing:
            for old_pid in list(_MULTI_SESSIONS.keys()):
                if old_pid not in clean_ids:
                    try:
                        _MULTI_SESSIONS[old_pid]["tab"].detach_and_cleanup()
                    except Exception:
                        pass
                    _MULTI_SESSIONS.pop(old_pid, None)
                    _MULTI_RESULTS.pop(old_pid, None)

        rows: list[dict[str, Any]] = []
        any_accounts_changed = False

        for pid in clean_ids:
            recipe = get_recipe(pid)
            assert recipe is not None
            if pid in live_by_pid:
                a = live_by_pid[pid]
                hl = (a.get("balanceInfo") or {}).get("headline") or "已连通可用"
                row = {
                    "providerId": pid,
                    "providerName": recipe["name"],
                    "badge": recipe.get("badge") or "",
                    "cnDirect": bool(recipe.get("cnDirect")),
                    "preferredMode": recipe.get("preferredMode") or "sms",
                    "supportedModes": recipe.get("supportedModes") or ["sms", "qr"],
                    "stage": "authorized",
                    "statusHint": f"本机已直连可用 · {hl}",
                    "authorizedResult": {"ok": True, "providerId": pid, "providerName": recipe["name"], "balanceHeadline": hl},
                }
                _MULTI_RESULTS[pid] = row
                rows.append(row)
                continue

            # Reuse active multi session for this pid if still alive, else open tab in current Chrome
            sess = _MULTI_SESSIONS.get(pid)
            if not sess:
                target_url = str(recipe.get("keyUrl") or recipe.get("loginUrl") or "")
                key_base = target_url.split("#")[0].rstrip("/").lower()
                login_pats = [str(p).lower() for p in (recipe.get("loginUrlPatterns") or [])]
                doms = _recipe_domains(recipe)
                tid = ""
                reused = False
                try:
                    for t in browser.get_page_targets():
                        tu = str(t.get("url") or "").lower()
                        if any(d in tu for d in doms) and ((key_base and key_base in tu) or any(lp in tu for lp in login_pats)):
                            tid = str(t.get("targetId") or "")
                            reused = True
                            break
                    if not tid:
                        tid = browser.create_target(target_url, background=False)
                    cdp_sid = browser.attach_target(tid)
                    tab = CDPTabSession(browser, tid, cdp_sid, owned_by_tokenspring=not reused)
                    sess = {
                        "sessionId": f"cdp_{uuid.uuid4().hex[:10]}",
                        "targetId": tid,
                        "tab": tab,
                        "recipe": recipe,
                        "logs": [],
                        "_capturedKey": "",
                        "capturedKeyMasked": "",
                        "authorizedResult": None,
                        "autoClaimOnLogin": True,
                        "autoAgree": bool(auto_agree),
                        "_autoClaimTried": False,
                        "phonePrefilled": False,
                        "smsSent": False,
                        "statusHint": "",
                    }
                    _MULTI_SESSIONS[pid] = sess
                    time.sleep(1.0 if reused else 2.0)
                except Exception as exc:
                    row = {
                        "providerId": pid,
                        "providerName": recipe["name"],
                        "stage": "error",
                        "statusHint": f"打开标签页失败：{str(exc)[:80]}",
                    }
                    _MULTI_RESULTS[pid] = row
                    rows.append(row)
                    continue

            tab = sess["tab"]
            sel = recipe.get("selectors") or {}
            try:
                snap = _capture_snapshot(sess, include_screenshot=False)
                # If already logged in via existing Chrome cookies, auto-claim immediately!
                if snap.get("stage") in ("logged_in", "key_ready") and not sess.get("_autoClaimTried"):
                    sess["_autoClaimTried"] = True
                    claimed = _claim_for_session(sess, auto_create=True)
                    if claimed.get("stage") == "authorized":
                        any_accounts_changed = True
                        row = _serialize_multi_row(pid, sess)
                        _MULTI_RESULTS[pid] = row
                        try:
                            tab.detach_and_cleanup()
                        except Exception:
                            pass
                        _MULTI_SESSIONS.pop(pid, None)
                        rows.append(row)
                        continue

                if auto_agree:
                    _tick_agreement_trusted(tab)

                # Auto-fill unified phone (switching to SMS tab first if page defaulted to password/QR) & optionally send SMS code
                if clean_phone:
                    r_ph = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "phone", "value": clean_phone, "selectors": sel.get("phoneInput") or []})
                    filled_ph = any((x.get("value") or {}).get("ok") for x in r_ph)
                    if not filled_ph:
                        r_ol = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": ["登录 / 注册", "登录/注册"]})
                        if any((x.get("value") or {}).get("ok") for x in r_ol):
                            time.sleep(1.5)
                        r_tab = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": ["短信登录", "验证码登录", "手机号登录", "手机验证码登录", "手机登录"]})
                        if any((x.get("value") or {}).get("ok") for x in r_tab):
                            time.sleep(0.7)
                        if auto_agree:
                            _tick_agreement_trusted(tab)
                        r_ph = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "phone", "value": clean_phone, "selectors": sel.get("phoneInput") or []})
                        filled_ph = any((x.get("value") or {}).get("ok") for x in r_ph)
                    if filled_ph:
                        sess["phonePrefilled"] = True
                        if auto_send_code and not sess.get("smsSent"):
                            time.sleep(0.25)
                            r_sc = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("sendCodeBtnText") or ["获取验证码", "发送验证码"]})
                            hit_sc = next(((x.get("value") or {}).get("clickedText") for x in r_sc if (x.get("value") or {}).get("ok")), "")
                            if hit_sc:
                                sess["smsSent"] = True
                                sess["statusHint"] = f"已填手机号并点击「{hit_sc}」，收到短信直接填码"
                                time.sleep(0.9)
                            else:
                                sess["statusHint"] = "手机号已自动填好，点「发验证码」获取短信"
                        else:
                            sess["statusHint"] = "手机号与协议已自动填好，点「发验证码」"

                # Capture snapshot (with QR crop if QR exists on page)
                _capture_snapshot(sess, include_screenshot=True)
                rows.append(_serialize_multi_row(pid, sess))
            except Exception as exc:
                rows.append({
                    "providerId": pid,
                    "providerName": recipe["name"],
                    "stage": "error",
                    "statusHint": f"读取状态失败：{str(exc)[:80]}",
                })

        # Return Chrome focus back to TokenSpring (:8789) so user stays on ONE page!
        if ts_tid:
            try:
                browser.activate_target(ts_tid)
            except Exception:
                pass

        res: dict[str, Any] = {
            "ok": True,
            "cdpConnected": True,
            "cdpPort": browser.port,
            "cdpBrowser": browser.browser_name,
            "rows": rows,
        }
        if any_accounts_changed:
            res["accounts"] = pool_store.list_accounts_ui()
            res["summary"] = pool_store.compute_pool_summary()
            res["agentManifest"] = balance_checker.build_agent_manifest()
        return res


def multi_state(*, screenshot_pid: str = "") -> dict[str, Any]:
    """Non-blocking poll across all active multi-provider rows; auto-claims any row that just finished login."""
    acquired = _ENGINE_LOCK.acquire(blocking=False)
    disc = discover_current_chrome_cdp()
    connected = bool(_BROWSER_CLIENT and _BROWSER_CLIENT.connected)
    if not acquired:
        rows = [_serialize_multi_row(pid, sess, include_shot=(pid == screenshot_pid)) for pid, sess in _MULTI_SESSIONS.items()]
        for pid, r in _MULTI_RESULTS.items():
            if pid not in _MULTI_SESSIONS:
                rows.append(dict(r))
        return {"ok": True, "busy": True, "cdpConnected": connected, "cdpPort": disc.get("port") or 9222, "rows": rows}

    try:
        rows: list[dict[str, Any]] = []
        any_changed = False
        for pid in list(_MULTI_SESSIONS.keys()):
            sess = _MULTI_SESSIONS.get(pid)
            if not sess:
                continue
            want_shot = (pid == screenshot_pid) or bool((sess.get("detected") or {}).get("hasQrCode"))
            try:
                snap = _capture_snapshot(sess, include_screenshot=want_shot)
                if snap.get("stage") in ("logged_in", "key_ready") and not sess.get("_autoClaimTried"):
                    sess["_autoClaimTried"] = True
                    claimed = _claim_for_session(sess, auto_create=True)
                    if claimed.get("stage") == "authorized":
                        any_changed = True
                        row = _serialize_multi_row(pid, sess)
                        _MULTI_RESULTS[pid] = row
                        try:
                            sess["tab"].detach_and_cleanup()
                        except Exception:
                            pass
                        _MULTI_SESSIONS.pop(pid, None)
                        rows.append(row)
                        continue
                rows.append(_serialize_multi_row(pid, sess, include_shot=(pid == screenshot_pid)))
            except Exception as exc:
                rows.append({
                    "providerId": pid,
                    "providerName": sess["recipe"]["name"],
                    "stage": "error",
                    "statusHint": f"标签页已关闭或断开：{str(exc)[:60]}",
                })
                _MULTI_SESSIONS.pop(pid, None)

        for pid, r in _MULTI_RESULTS.items():
            if pid not in _MULTI_SESSIONS and not any(x.get("providerId") == pid for x in rows):
                rows.append(dict(r))

        out: dict[str, Any] = {
            "ok": True,
            "cdpConnected": connected,
            "cdpPort": disc.get("port") or 9222,
            "rows": rows,
        }
        if any_changed:
            out["accounts"] = pool_store.list_accounts_ui()
            out["summary"] = pool_store.compute_pool_summary()
            out["agentManifest"] = balance_checker.build_agent_manifest()
        return out
    finally:
        _ENGINE_LOCK.release()


def multi_send_code(provider_id: str, phone: str = "", *, auto_agree: bool = True) -> dict[str, Any]:
    with _ENGINE_LOCK:
        sess = _MULTI_SESSIONS.get(provider_id)
        if not sess:
            prep = multi_prepare([provider_id], phone=phone, auto_send_code=True, auto_agree=auto_agree, keep_existing=True)
            if not prep.get("ok"):
                return prep
            row = next((r for r in (prep.get("rows") or []) if r.get("providerId") == provider_id), None)
            out: dict[str, Any] = {"ok": True, "row": row}
            for k in ("accounts", "summary", "agentManifest"):
                if k in prep:
                    out[k] = prep[k]
            return out
        tab: CDPTabSession = sess["tab"]
        sel = sess["recipe"].get("selectors") or {}
        try:
            if auto_agree:
                _tick_agreement_trusted(tab)
            clean_phone = phone.strip()
            if clean_phone:
                r_ph = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "phone", "value": clean_phone, "selectors": sel.get("phoneInput") or []})
                filled_ph = any((x.get("value") or {}).get("ok") for x in r_ph)
                if not filled_ph:
                    r_tab = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": ["短信登录", "验证码登录", "手机号登录", "手机验证码登录", "手机登录"]})
                    if any((x.get("value") or {}).get("ok") for x in r_tab):
                        time.sleep(0.65)
                        if auto_agree:
                            _tick_agreement_trusted(tab)
                        r_ph = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "phone", "value": clean_phone, "selectors": sel.get("phoneInput") or []})
                        filled_ph = any((x.get("value") or {}).get("ok") for x in r_ph)
                if filled_ph:
                    sess["phonePrefilled"] = True
            time.sleep(0.25)
            r_sc = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("sendCodeBtnText") or ["获取验证码", "发送验证码"]})
            hit = next(((x.get("value") or {}).get("clickedText") for x in r_sc if (x.get("value") or {}).get("ok")), "")
            if hit:
                sess["smsSent"] = True
                sess["statusHint"] = f"已点击「{hit}」，收到短信直接填验证码"
            else:
                sess["statusHint"] = "未匹配到发码按钮，可点「切标签」手动点一下"
            time.sleep(1.0)
            _capture_snapshot(sess, include_screenshot=True)
            return {"ok": True, "row": _serialize_multi_row(provider_id, sess, include_shot=True)}
        except Exception as exc:
            return {"ok": False, "error": f"触发发码失败：{exc}"}


def multi_submit_code(provider_id: str, code: str, *, auto_agree: bool = True) -> dict[str, Any]:
    clean_code = (code or "").strip()
    if not clean_code:
        return {"ok": False, "error": "请先输入验证码"}
    with _ENGINE_LOCK:
        sess = _MULTI_SESSIONS.get(provider_id)
        if not sess:
            return {"ok": False, "error": "请先点上方「一键准备并自动发码」打开该平台"}
        tab: CDPTabSession = sess["tab"]
        sel = sess["recipe"].get("selectors") or {}
        try:
            if auto_agree:
                _tick_agreement_trusted(tab)
            r = tab.eval_in_all_frames(_FILL_INPUT_FN, {"kind": "code", "value": clean_code, "selectors": sel.get("codeInput") or []})
            if not any((x.get("value") or {}).get("ok") for x in r):
                return {"ok": False, "error": "未找到验证码输入框，可点「切标签」确认页面状态"}
            time.sleep(0.3)
            r2 = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("submitBtnText") or ["登录", "立即登录", "注册 / 登录", "登录/注册", "Continue", "Sign in", "Verify"]})
            if not any((x.get("value") or {}).get("ok") for x in r2):
                tab.press_key("Enter")
            sess["statusHint"] = "已提交验证码，正在校验登录并自动领 Key…"
            time.sleep(2.4)
            snap = _capture_snapshot(sess, include_screenshot=True)
            out: dict[str, Any] = {"ok": True}
            if snap.get("stage") in ("logged_in", "key_ready"):
                sess["_autoClaimTried"] = True
                claimed = _claim_for_session(sess, auto_create=True)
                if claimed.get("accounts"):
                    out["accounts"] = claimed["accounts"]
                    out["summary"] = claimed["summary"]
                    out["agentManifest"] = claimed["agentManifest"]
                if claimed.get("stage") == "authorized":
                    row = _serialize_multi_row(provider_id, sess)
                    _MULTI_RESULTS[provider_id] = row
                    try:
                        tab.detach_and_cleanup()
                    except Exception:
                        pass
                    _MULTI_SESSIONS.pop(provider_id, None)
                    out["row"] = row
                    return out
            out["row"] = _serialize_multi_row(provider_id, sess, include_shot=True)
            return out
        except Exception as exc:
            return {"ok": False, "error": f"提交验证码失败：{exc}"}


def multi_switch_qr(provider_id: str) -> dict[str, Any]:
    with _ENGINE_LOCK:
        sess = _MULTI_SESSIONS.get(provider_id)
        if not sess:
            prep = multi_prepare([provider_id], phone="", auto_send_code=False, keep_existing=True)
            if not prep.get("ok"):
                return prep
            sess = _MULTI_SESSIONS.get(provider_id)
            if not sess:
                row = next((r for r in (prep.get("rows") or []) if r.get("providerId") == provider_id), None)
                out: dict[str, Any] = {"ok": True, "row": row}
                for k in ("accounts", "summary", "agentManifest"):
                    if k in prep:
                        out[k] = prep[k]
                return out
        tab: CDPTabSession = sess["tab"]
        sel = sess["recipe"].get("selectors") or {}
        try:
            r = tab.eval_in_all_frames(_CLICK_TEXT_FN, {"texts": sel.get("qrSwitchText") or ["扫码登录", "微信登录", "支付宝", "二维码"]})
            hit = next(((x.get("value") or {}).get("clickedText") for x in r if (x.get("value") or {}).get("ok")), "")
            sess["statusHint"] = f"已切到「{hit}」，手机扫码后自动领 Key 入池" if hit else "未匹配扫码按钮，可点「切标签」手动点二维码图标"
            time.sleep(1.1)
            _capture_snapshot(sess, include_screenshot=True)
            return {"ok": True, "row": _serialize_multi_row(provider_id, sess, include_shot=True)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def multi_claim(provider_id: str) -> dict[str, Any]:
    with _ENGINE_LOCK:
        sess = _MULTI_SESSIONS.get(provider_id)
        if not sess:
            return {"ok": False, "error": "该平台当前没有活跃标签页"}
        try:
            claimed = _claim_for_session(sess, auto_create=True)
            out: dict[str, Any] = {"ok": True}
            if claimed.get("accounts"):
                out["accounts"] = claimed["accounts"]
                out["summary"] = claimed["summary"]
                out["agentManifest"] = claimed["agentManifest"]
            if claimed.get("stage") == "authorized":
                row = _serialize_multi_row(provider_id, sess)
                _MULTI_RESULTS[provider_id] = row
                try:
                    sess["tab"].detach_and_cleanup()
                except Exception:
                    pass
                _MULTI_SESSIONS.pop(provider_id, None)
                out["row"] = row
            else:
                out["row"] = _serialize_multi_row(provider_id, sess, include_shot=True)
            return out
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def multi_focus(provider_id: str) -> dict[str, Any]:
    with _ENGINE_LOCK:
        sess = _MULTI_SESSIONS.get(provider_id)
        if not sess:
            return {"ok": False, "error": "该平台当前没有活跃标签页"}
        try:
            tab: CDPTabSession = sess["tab"]
            tab.browser.activate_target(tab.target_id)
            tab.send("Page.bringToFront", timeout=2.5)
            subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to activate'], timeout=3, check=False)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def multi_close(provider_id: str = "") -> dict[str, Any]:
    with _ENGINE_LOCK:
        targets = [provider_id] if provider_id else list(_MULTI_SESSIONS.keys())
        for pid in targets:
            sess = _MULTI_SESSIONS.pop(pid, None)
            if sess:
                try:
                    sess["tab"].detach_and_cleanup()
                except Exception:
                    pass
            _MULTI_RESULTS.pop(pid, None)
        if not provider_id:
            _MULTI_RESULTS.clear()
    return {"ok": True, "rows": []}

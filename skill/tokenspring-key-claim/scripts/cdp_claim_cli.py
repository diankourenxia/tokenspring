#!/usr/bin/env python3
"""
TokenSpring CDP Key Claim CLI
=============================
Drives the TokenSpring local Chrome CDP login & key-claiming flow from terminal
or AI agents without printing raw secrets or bloated base64 screenshots to stdout.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = "http://127.0.0.1:8789"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _call(path: str, *, method: str = "GET", body: dict[str, Any] | None = None, timeout: int = 45) -> dict[str, Any]:
    url = f"{BASE_URL}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as he:
        raw = he.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": False, "error": f"HTTP {he.code}: {raw[:200]}"}
    except Exception as exc:
        return {"ok": False, "error": f"无法连接算力泉服务 ({BASE_URL})：{exc}"}


def _strip_media(resp: dict[str, Any], *, save_shot: str = "", save_qr: str = "") -> dict[str, Any]:
    out = dict(resp)
    shot = str(out.pop("screenshotDataUrl", "") or "")
    qr = str(out.pop("qrDataUrl", "") or "")
    out["hasScreenshot"] = bool(shot)
    out["hasQrImage"] = bool(qr)
    if save_shot and shot.startswith("data:image/"):
        b64 = shot.split(",", 1)[1]
        p = Path(save_shot).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(base64.b64decode(b64))
        out["savedScreenshot"] = str(p)
    if save_qr and qr.startswith("data:image/"):
        b64 = qr.split(",", 1)[1]
        p = Path(save_qr).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(base64.b64decode(b64))
        out["savedQr"] = str(p)
    if isinstance(out.get("row"), dict):
        out["row"] = _strip_media(out["row"], save_shot=save_shot, save_qr=save_qr)
    if isinstance(out.get("rows"), list):
        out["rows"] = [
            _strip_media(r) if isinstance(r, dict) else r
            for r in out["rows"]
        ]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="算力泉 TokenSpring — CDP 登录领 Key CLI")
    ap.add_argument("--save-shot", default="", help="将当前浏览器画面 JPEG 保存到此路径")
    ap.add_argument("--save-qr", default="", help="将识别到的登录二维码 PNG 保存到此路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出所有支持 CDP 自动领 Key 的免费厂商与当前 Chrome CDP 状态")
    sub.add_parser("connect", help="连接当前正在使用的 Chrome 网页 CDP（首次需在 Chrome 弹窗点允许）")

    p_start = sub.add_parser("start", help="打开指定厂商登录/密钥页")
    p_start.add_argument("provider", help="厂商 ID，如 siliconflow / modelscope / zhipu / dashscope / openrouter / groq / nvidia-nim")
    p_start.add_argument("--mode", default="", choices=["", "sms", "qr", "email"], help="初始登录方式")
    p_start.add_argument("--phone", default="", help="统一默认手机号（打开后自动预填）")

    sub.add_parser("state", help="查看当前 CDP 会话状态（登录态、检测到表单/二维码/人机验证）")

    p_phone = sub.add_parser("fill-phone", help="填入手机号并可选触发发送验证码")
    p_phone.add_argument("phone", help="手机号")
    p_phone.add_argument("--no-send", action="store_true", help="只填手机号，不自动点获取验证码")

    p_code = sub.add_parser("fill-code", help="填入短信/邮箱验证码并提交登录")
    p_code.add_argument("code", help="验证码")
    p_code.add_argument("--no-submit", action="store_true", help="只填验证码，不自动提交")

    p_email = sub.add_parser("fill-email", help="填入邮箱（与可选密码）并继续")
    p_email.add_argument("email", help="邮箱")
    p_email.add_argument("--password", default="", help="密码（可选）")

    sub.add_parser("switch-qr", help="尝试切到官网扫码登录标签")
    sub.add_parser("tick-agree", help="自动勾选官网用户服务协议复选框（兼容原生与自定义组件）")
    sub.add_parser("goto-keys", help="跳转到官网 API 密钥管理页")
    sub.add_parser("focus", help="将 Chrome 窗口呼出到前台（供用户手动过人机验证或 OAuth）")

    p_mprep = sub.add_parser("multi-prepare", help="一次输入手机号，同时为勾选的多家平台打开当前 Chrome 标签页并自动填号/发码")
    p_mprep.add_argument("providers", nargs="?", default="", help="逗号分隔厂商 ID，如 siliconflow,modelscope,dashscope（留空可配 --cn-direct）")
    p_mprep.add_argument("--cn-direct", action="store_true", help="一键选择全部国内直连免费平台")
    p_mprep.add_argument("--phone", default="", help="统一手机号（一次输入，所有平台复用）")
    p_mprep.add_argument("--no-send", action="store_true", help="只填手机号，不自动点发验证码")

    p_mstate = sub.add_parser("multi-state", help="查询所有并发平台的当前状态（自动为已扫码/已登录行领 Key 入池）")
    p_mstate.add_argument("--shot-pid", default="", help="可选：只抓取某一家平台的画面截图")

    p_mcode = sub.add_parser("multi-code", help="向指定平台提交短信验证码并自动领 Key 入池")
    p_mcode.add_argument("provider", help="厂商 ID")
    p_mcode.add_argument("code", help="收到的短信验证码")

    p_msend = sub.add_parser("multi-send", help="给指定平台重新发送短信验证码")
    p_msend.add_argument("provider", help="厂商 ID")
    p_msend.add_argument("--phone", default="", help="可选手机号")

    p_mclose = sub.add_parser("multi-close", help="关闭算力泉打开的临时标签页（保留用户自己开的标签页）")
    p_mclose.add_argument("provider", nargs="?", default="", help="留空关闭全部临时页，或指定某家厂商 ID")

    p_qstart = sub.add_parser("queue-start", help="一键批量直连授权勾选的多家厂商（已登录自动免操领 Key 入池）")
    p_qstart.add_argument("providers", nargs="?", default="", help="逗号分隔的厂商 ID，如 siliconflow,modelscope,dashscope（留空可配 --cn-direct）")
    p_qstart.add_argument("--cn-direct", action="store_true", help="一键批量勾选全部国内直连免费厂商")
    p_qstart.add_argument("--phone", default="", help="统一默认手机号（全队列所有厂商自动复用预填）")
    sub.add_parser("queue-next", help="进入批量直连队列的下一家厂商")
    sub.add_parser("queue-skip", help="跳过当前厂商并进入队列下一家")
    sub.add_parser("queue-stop", help="清空批量直连队列并关闭会话")

    p_claim = sub.add_parser("claim", help="自动进入密钥页创建/捕获 Key 并直接入池核验真实余额")
    p_claim.add_argument("--no-create", action="store_true", help="仅读取页面上已有/复制的 Key，不自动点击新建")

    p_click = sub.add_parser("click", help="按归一化坐标 (0..1) 点击画面")
    p_click.add_argument("rx", type=float)
    p_click.add_argument("ry", type=float)

    sub.add_parser("stop", help="关闭当前 CDP 会话（保留 Chrome 登录 Cookie）")

    args = ap.parse_args()
    if args.cmd == "list":
        res = _call("/api/cdp/providers")
    elif args.cmd == "connect":
        res = _call("/api/cdp/connect", method="POST", body={}, timeout=45)
    elif args.cmd == "start":
        res = _call("/api/cdp/start", method="POST", body={"providerId": args.provider, "mode": args.mode, "defaultPhone": args.phone})
    elif args.cmd == "state":
        want = "1" if (args.save_shot or args.save_qr) else "0"
        res = _call(f"/api/cdp/session?screenshot={want}")
    elif args.cmd == "fill-phone":
        res = _call("/api/cdp/action", method="POST", body={"action": "fill_phone", "phone": args.phone, "alsoSendCode": not args.no_send})
    elif args.cmd == "fill-code":
        res = _call("/api/cdp/action", method="POST", body={"action": "fill_code", "code": args.code, "alsoSubmit": not args.no_submit})
    elif args.cmd == "fill-email":
        res = _call("/api/cdp/action", method="POST", body={"action": "fill_email", "email": args.email, "password": args.password, "alsoSubmit": True})
    elif args.cmd == "switch-qr":
        res = _call("/api/cdp/action", method="POST", body={"action": "switch_qr"})
    elif args.cmd == "tick-agree":
        res = _call("/api/cdp/action", method="POST", body={"action": "tick_agree"})
    elif args.cmd == "goto-keys":
        res = _call("/api/cdp/action", method="POST", body={"action": "goto_keys"})
    elif args.cmd == "focus":
        res = _call("/api/cdp/focus", method="POST", body={})
    elif args.cmd == "multi-prepare":
        pids = [x.strip() for x in (args.providers or "").split(",") if x.strip()]
        if args.cn_direct and not pids:
            plist = _call("/api/cdp/providers").get("providers") or []
            pids = [p["providerId"] for p in plist if p.get("cnDirect")]
        res = _call(
            "/api/cdp/multi/prepare",
            method="POST",
            body={"providerIds": pids, "phone": args.phone, "autoSendCode": not args.no_send, "autoAgree": True},
            timeout=90,
        )
    elif args.cmd == "multi-state":
        qs = f"?shotPid={args.shot_pid}" if args.shot_pid else ""
        res = _call(f"/api/cdp/multi/state{qs}")
    elif args.cmd == "multi-code":
        res = _call("/api/cdp/multi/submit-code", method="POST", body={"providerId": args.provider, "code": args.code, "autoAgree": True}, timeout=60)
    elif args.cmd == "multi-send":
        res = _call("/api/cdp/multi/send-code", method="POST", body={"providerId": args.provider, "phone": args.phone, "autoAgree": True}, timeout=45)
    elif args.cmd == "multi-close":
        res = _call("/api/cdp/multi/close", method="POST", body={"providerId": args.provider})
    elif args.cmd == "queue-start":
        pids = [x.strip() for x in (args.providers or "").split(",") if x.strip()]
        if args.cn_direct and not pids:
            plist = _call("/api/cdp/providers").get("providers") or []
            pids = [p["providerId"] for p in plist if p.get("cnDirect")]
        res = _call("/api/cdp/queue/start", method="POST", body={"providerIds": pids, "autoClaimOnLogin": True, "autoAgree": True, "defaultPhone": args.phone})
    elif args.cmd == "queue-next":
        res = _call("/api/cdp/queue/next", method="POST", body={})
    elif args.cmd == "queue-skip":
        res = _call("/api/cdp/queue/skip", method="POST", body={})
    elif args.cmd == "queue-stop":
        res = _call("/api/cdp/queue/stop", method="POST", body={})
    elif args.cmd == "claim":
        res = _call("/api/cdp/claim-key", method="POST", body={"autoCreate": not args.no_create})
    elif args.cmd == "click":
        res = _call("/api/cdp/action", method="POST", body={"action": "click_xy", "rx": args.rx, "ry": args.ry})
    elif args.cmd == "stop":
        res = _call("/api/cdp/stop", method="POST", body={})
    else:
        return 2

    clean = _strip_media(res, save_shot=args.save_shot, save_qr=args.save_qr)
    print(json.dumps(clean, ensure_ascii=False, indent=2))
    return 0 if clean.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

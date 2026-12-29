#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Daily Quota Utilization Review Engine
============================================================
Computes daily quota utilization metrics, day-over-day deltas, tier/channel
breakdowns, top models, failure categorization, and automated optimization
hints using sanitized pool state + `data/request-logs.jsonl` (zero plaintext
API keys). Can run both in-process inside `serve.py` and standalone via CLI.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

import alerts
import pool_store

BASE = "http://127.0.0.1:8789"
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

TIER_LABELS = {
    "daily_reset": "日清零（优先吃满）",
    "expiring_grant": "限时免费包（多模型）",
    "permanent_free": "永久免费兜底",
    "paid": "付费/非免费池",
}


def reviews_dir() -> Path:
    return pool_store.DATA_DIR / "daily-reviews"


def _get_json(path: str, timeout: int = 8) -> dict[str, Any] | None:
    try:
        with _NO_PROXY.open(f"{BASE}{path}", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def _validate_day(day_str: str | None) -> tuple[str, dt.date]:
    now = pool_store.now_shanghai()
    target_day = (day_str or now.strftime("%Y-%m-%d")).strip()
    if not _DATE_RE.match(target_day):
        raise ValueError(f"日期格式必须是 YYYY-MM-DD，收到: {target_day!r}")
    try:
        parsed = dt.date.fromisoformat(target_day)
    except ValueError as exc:
        raise ValueError(f"无效日期: {target_day!r}") from exc
    return target_day, parsed


def _load_logs_for_day(day_str: str) -> list[dict[str, Any]]:
    lp = pool_store.LOGS_PATH
    if not lp.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in lp.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or f'"{day_str}' not in line:
            continue
        try:
            obj = json.loads(line)
            if str(obj.get("ts") or "").startswith(day_str):
                out.append(obj)
        except Exception:
            continue
    return out


def list_saved_reviews(limit: int = 30) -> list[dict[str, Any]]:
    rdir = reviews_dir()
    if not rdir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for fp in sorted(rdir.glob("*.md"), key=lambda p: p.name, reverse=True):
        day = fp.stem
        if not _DATE_RE.match(day):
            continue
        try:
            st = fp.stat()
            mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=pool_store.SHANGHAI_TZ).isoformat(timespec="seconds")
            items.append({
                "date": day,
                "filename": fp.name,
                "bytes": st.st_size,
                "updatedAt": mtime,
                "path": str(fp),
            })
        except OSError:
            continue
        if len(items) >= max(1, limit):
            break
    return items


def generate_daily_review(
    day_str: str | None = None,
    *,
    save: bool = False,
    in_process: bool = True,
) -> dict[str, Any]:
    now = pool_store.now_shanghai()
    target_day, parsed_day = _validate_day(day_str)
    is_today = target_day == now.strftime("%Y-%m-%d")
    prev_day = (parsed_day - dt.timedelta(days=1)).isoformat()

    if in_process:
        gateway_online = True
        accounts = pool_store.list_accounts_ui()
        summary = pool_store.compute_pool_summary()
        settings = pool_store.load_settings()
        budget = pool_store.get_budget_status()
        all_alerts = alerts.list_alerts(limit=50)
    else:
        health = _get_json("/health")
        accs_res = _get_json("/api/accounts")
        alerts_res = _get_json("/api/alerts?limit=50")
        settings_res = _get_json("/api/settings")
        billing_res = _get_json("/api/billing/overview")

        gateway_online = bool(health and health.get("ok"))
        accounts = (accs_res or {}).get("accounts") if accs_res else pool_store.list_accounts_ui()
        summary = (health or {}).get("summary") if health else pool_store.compute_pool_summary()
        settings = (settings_res or {}).get("settings") if settings_res else pool_store.load_settings()
        budget = (billing_res or {}).get("budget") if billing_res else pool_store.get_budget_status()
        all_alerts = (alerts_res or {}).get("alerts") if alerts_res else alerts.list_alerts(limit=50)

    day_alerts = [a for a in all_alerts if str(a.get("ts") or "").startswith(target_day)]

    day_logs = _load_logs_for_day(target_day)
    prev_logs = _load_logs_for_day(prev_day)

    ok_rows = [x for x in day_logs if x.get("ok")]
    fail_rows = [x for x in day_logs if not x.get("ok")]
    fo_saved = sum(1 for x in ok_rows if int(x.get("failoverCount") or 0) > 0)
    tot_tokens = sum(int(x.get("totalTokens") or 0) for x in ok_rows)
    est_saved_cny = (tot_tokens / 1_000_000.0) * 2.0  # conservative ¥2 / 1M tokens market baseline
    success_rate = (len(ok_rows) / len(day_logs) * 100.0) if day_logs else 100.0

    prev_ok = [x for x in prev_logs if x.get("ok")]
    prev_tokens = sum(int(x.get("totalTokens") or 0) for x in prev_ok)
    delta_calls = len(day_logs) - len(prev_logs)
    delta_tokens = tot_tokens - prev_tokens

    tier_map: dict[str, dict[str, Any]] = {}
    prov_log_ok = Counter(str(x.get("providerId") or "") for x in ok_rows)
    prov_log_tok: dict[str, int] = {}
    for x in ok_rows:
        pid = str(x.get("providerId") or "")
        prov_log_tok[pid] = prov_log_tok.get(pid, 0) + int(x.get("totalTokens") or 0)

    acc_rows: list[dict[str, Any]] = []
    for a in accounts:
        pid = str(a.get("providerId") or "")
        tier = str(a.get("quotaResetTier") or pool_store.get_quota_reset_tier(pid))
        t = tier_map.setdefault(tier, {"total": 0, "healthy": 0, "used": 0, "limit": 0, "tokens": 0})
        t["total"] += 1
        if a.get("effectiveStatus") == "healthy" and a.get("inPool"):
            t["healthy"] += 1
        used_n = int(a.get("usedToday") or 0) if is_today else int(prov_log_ok.get(pid, 0))
        tok_n = int(a.get("tokensToday") or 0) if is_today else int(prov_log_tok.get(pid, 0))
        lim_n = int(a.get("dailyLimit") or 0)
        if a.get("inPool"):
            t["limit"] += lim_n
        t["used"] += used_n
        t["tokens"] += tok_n
        pct = round((used_n / max(1, lim_n)) * 100.0, 2) if lim_n > 0 else 0.0
        acc_rows.append({
            "providerId": pid,
            "tier": tier,
            "inPool": bool(a.get("inPool")),
            "status": str(a.get("effectiveStatus") or ""),
            "used": used_n,
            "limit": lim_n,
            "pct": pct,
            "tokens": tok_n,
            "errorsToday": int(a.get("errorsToday") or 0) if is_today else 0,
            "ewmaMs": int(a.get("ewmaLatencyMs") or 0),
            "defaultModel": str(a.get("defaultModel") or ""),
            "activeModels": int(a.get("activeModelCount") or len(a.get("models") or [])),
            "exhaustedModels": int(a.get("exhaustedModelsCount") or 0),
        })
    acc_rows.sort(key=lambda r: (r["pct"], r["tokens"]), reverse=True)

    by_hour = Counter(str(x.get("ts") or "")[11:13] for x in day_logs if len(str(x.get("ts") or "")) >= 13)
    top_hours = ", ".join(f"{h}:00 ({c}次)" for h, c in by_hour.most_common(4)) or "暂无"
    by_src = Counter(str(x.get("source") or "gateway").split(":")[0] for x in day_logs)
    src_str = ", ".join(f"{k}:{v}" for k, v in by_src.most_common()) or "暂无"
    top_models = Counter(f"{x.get('providerId')}/{x.get('actualModel')}" for x in ok_rows).most_common(8)

    fail_reasons: Counter[tuple[str, str]] = Counter()
    for f in fail_rows:
        err = str(f.get("error") or "")
        if "timed out" in err.lower():
            reason = "读取超时 (timeout)"
        elif "Request too large" in err:
            reason = "请求过大 (429 Request too large)"
        elif "429" in err:
            reason = "限流 (HTTP 429)"
        elif "402" in err or "quota" in err.lower() or "余额" in err:
            reason = "配额/余额耗尽 (HTTP 402)"
        elif "404" in err or "410" in err:
            reason = "模型下线 (404/410)"
        elif "EOF" in err or "urlopen" in err:
            reason = "TLS/网络抖动"
        else:
            reason = err[:45] or "未知错误"
        fail_reasons[(reason, str(f.get("requestedModel") or ""))] += 1

    hints: list[str] = []
    dr = tier_map.get("daily_reset") or {"used": 0, "limit": 0, "tokens": 0}
    dr_used = int(dr.get("used") or 0)
    dr_limit = int(dr.get("limit") or 0)
    dr_pct = (dr_used / max(1, dr_limit) * 100.0) if dr_limit else 0.0
    if dr_pct < 15.0 and dr_limit > 0:
        idle_daily = [r["providerId"] for r in acc_rows if r["tier"] == "daily_reset" and r["inPool"] and r["pct"] < 5.0]
        if idle_daily:
            hints.append(
                f"日清零额度利用率仅 {dr_pct:.1f}%，午夜前闲置较多（{', '.join(idle_daily[:5])}），可把离线批量跑数/评测任务指向 `auto:free` 充分利用。"
            )
    timeout_cnt = sum(v for (reason, _), v in fail_reasons.items() if "超时" in reason)
    if timeout_cnt >= 5:
        hints.append(
            f"今日出现 {timeout_cnt} 次读取超时，建议对长文摘要/大批量任务优先使用流式 `stream=true` 或适当调高 `requestTimeoutSec`。"
        )
    degraded = [r["providerId"] for r in acc_rows if not r["inPool"] or r["status"] not in ("healthy",)]
    if degraded:
        hints.append(f"异常/未入池通道：{', '.join(degraded)}，可在控制台查看告警并决定是否补验证或换活模型。")
    if not hints:
        hints.append("今日各通道运行平稳，免费池健康度与切号兜底表现良好。")

    daily_cap = int(summary.get("dailyCapacity") or 0)
    calls_pool = int(summary.get("callsToday") or 0) if is_today else len(day_logs)
    overall_pct = (calls_pool / max(1, daily_cap) * 100.0) if daily_cap else 0.0
    paid_spent = float(budget.get("spentCnyToday") or 0.0) if is_today else 0.0
    paid_calls = int(budget.get("paidCallsToday") or 0) if is_today else 0

    tiers_list: list[dict[str, Any]] = []
    for tk in ("daily_reset", "expiring_grant", "permanent_free", "paid"):
        tv = tier_map.get(tk)
        if not tv:
            continue
        tpct = round((tv["used"] / max(1, tv["limit"]) * 100.0) if tv["limit"] else 0.0, 2)
        tiers_list.append({
            "tier": tk,
            "label": TIER_LABELS.get(tk, tk),
            "healthy": tv["healthy"],
            "total": tv["total"],
            "used": tv["used"],
            "limit": tv["limit"],
            "utilizationPct": tpct,
            "tokens": tv["tokens"],
        })

    lines = [
        f"# 算力泉 TokenSpring 每日利用率复盘（{target_day}）",
        "",
        f"> 生成时间：{now.strftime('%Y-%m-%d %H:%M:%S')} (Asia/Shanghai) · 网关状态：{'在线' if gateway_online else '离线'} · 当前策略：`{settings.get('strategy')}`",
        "",
        "## 一、核心指标总览",
        f"- **请求与成功率**：对外承接 **{len(day_logs)}** 次（较昨日 `{delta_calls:+d}`），成功 **{len(ok_rows)}** 次（**{success_rate:.1f}%**），失败 **{len(fail_rows)}** 次，自动切号救回 **{fo_saved}** 次。",
        f"- **Token 与省钱估算**：累计消耗 **{tot_tokens:,} Token**（较昨日 `{delta_tokens:+,}`），付费兜底实际支出 **¥{paid_spent:.3f}**（{paid_calls} 次），按市场均价保守估算省下约 **¥{est_saved_cny:.2f}**。",
        f"- **号池与日容量利用率**：**{summary.get('healthyAccounts')}/{summary.get('inPoolAccounts')}** 入池通道健康，池内尝试 **{calls_pool} / {daily_cap:,}** 次（**{overall_pct:.2f}%**）。",
        f"- **日清零真实利用率（核心防浪费指标）**：**{dr_used:,} / {dr_limit:,}** 次（**{dr_pct:.2f}%**，零点清空；限时包与永久免费不计入日浪费）。",
        f"- **流量分布**：高峰时段 {top_hours}；来源分布 {src_str}。",
        "",
        "## 二、配额层级利用率",
        "| 配额层级 | 健康通道 | 用量 / 日上限 | 利用率 | Token 消耗 |",
        "|---|---:|---:|---:|---:|",
    ]
    for tv in tiers_list:
        lines.append(
            f"| {tv['label']} | {tv['healthy']}/{tv['total']} | {tv['used']:,} / {tv['limit']:,} | {tv['utilizationPct']:.2f}% | {tv['tokens']:,} |"
        )

    lines.extend([
        "",
        "## 三、各通道详细利用率",
        "| 供应商 | 层级 | 状态 | 用量 / 上限 | 利用率 | Token | 均延迟 | 活/耗尽模型 | 当前默认模型 |",
        "|---|---|---|---|---:|---:|---:|---:|---|",
    ])
    for r in acc_rows:
        st_badge = "健康" if (r["inPool"] and r["status"] == "healthy") else ("未入池" if not r["inPool"] else r["status"])
        lines.append(
            f"| `{r['providerId']}` | {r['tier']} | {st_badge} | {r['used']}/{r['limit']} | {r['pct']:.2f}% | {r['tokens']:,} | {r['ewmaMs']}ms | {r['activeModels']}/{r['exhaustedModels']} | `{r['defaultModel']}` |"
        )

    lines.extend(["", "## 四、热门调用模型 Top 8"])
    if top_models:
        for m, c in top_models:
            lines.append(f"- `{m}`：{c} 次")
    else:
        lines.append("- 今日暂无成功调用记录")

    lines.extend(["", "## 五、失败归因与告警"])
    if fail_reasons:
        for (reason, route), cnt in fail_reasons.most_common(8):
            lines.append(f"- **{cnt} 次** · {reason}（路由：`{route}`）")
    else:
        lines.append("- 今日零失败记录")

    if day_alerts:
        lines.append("")
        lines.append(f"**今日新增告警（{len(day_alerts)} 条）**：")
        for a in day_alerts[:6]:
            lines.append(f"- `{str(a.get('ts') or '')[11:19]}` [{a.get('level')}] {a.get('title')}")

    lines.extend(["", "## 六、优化建议"])
    for h in hints:
        lines.append(f"- {h}")

    report_md = "\n".join(lines) + "\n"
    out_path: Path | None = None
    if save:
        rdir = reviews_dir()
        rdir.mkdir(parents=True, exist_ok=True)
        out_path = rdir / f"{target_day}.md"
        out_path.write_text(report_md, encoding="utf-8")

    return {
        "ok": True,
        "date": target_day,
        "previousDate": prev_day,
        "isToday": is_today,
        "generatedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "Asia/Shanghai",
        "gatewayOnline": gateway_online,
        "strategy": str(settings.get("strategy") or "daily_quota_first"),
        "summary": {
            "requestsToday": len(day_logs),
            "deltaRequests": delta_calls,
            "successCount": len(ok_rows),
            "failureCount": len(fail_rows),
            "successRatePct": round(success_rate, 2),
            "failoverSaved": fo_saved,
            "totalTokens": tot_tokens,
            "deltaTokens": delta_tokens,
            "estSavedCny": round(est_saved_cny, 2),
            "paidSpentCny": round(paid_spent, 4),
            "paidCallsToday": paid_calls,
            "healthyAccounts": int(summary.get("healthyAccounts") or 0),
            "inPoolAccounts": int(summary.get("inPoolAccounts") or 0),
            "callsPool": calls_pool,
            "dailyCapacity": daily_cap,
            "overallUtilizationPct": round(overall_pct, 2),
            "dailyResetUsed": dr_used,
            "dailyResetLimit": dr_limit,
            "dailyResetUtilizationPct": round(dr_pct, 2),
        },
        "traffic": {
            "topHours": [{"hour": f"{h}:00", "count": c} for h, c in by_hour.most_common(6)],
            "sources": dict(by_src.most_common()),
        },
        "tiers": tiers_list,
        "channels": acc_rows,
        "topModels": [{"model": m, "count": c} for m, c in top_models],
        "failures": [
            {"reason": reason, "route": route, "count": cnt}
            for (reason, route), cnt in fail_reasons.most_common(10)
        ],
        "alerts": [
            {
                "ts": a.get("ts"),
                "level": a.get("level"),
                "title": a.get("title"),
                "providerId": a.get("providerId"),
            }
            for a in day_alerts[:10]
        ],
        "hints": hints,
        "saved": bool(save),
        "savedPath": str(out_path) if out_path else "",
        "markdown": report_md,
    }


def build_daily_review(
    day_str: str | None = None,
    *,
    save: bool = True,
    in_process: bool = False,
) -> tuple[str, Path]:
    res = generate_daily_review(day_str, save=save, in_process=in_process)
    out = Path(res["savedPath"]) if res.get("savedPath") else (reviews_dir() / f"{res['date']}.md")
    return str(res["markdown"]), out

#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Call & Download Analytics + Sanitized Export Engine
==========================================================================
Zero-dependency telemetry & reporting module:
  - Fast mtime-cached aggregation over `data/request-logs.jsonl` (1d / 7d / 30d / all)
  - Provider / Model / Source / Route / Client breakdowns + daily trend bars
  - GitHub Releases download counts (cached 30 min, graceful offline fallback)
  - Local download/export counter persisted in `data/download-stats.json` (0600)
  - Sanitized CSV (UTF-8 BOM) / JSON / Markdown one-click export (ZERO plaintext keys)
"""
from __future__ import annotations

import csv
import io
import json
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import agent_quotas
import model_quality
import pool_store

_LOCK = threading.RLock()
_ANALYTICS_CACHE: dict[tuple[float, int, int], dict[str, Any]] = {}
_GH_CACHE: tuple[float, dict[str, Any] | None] = (0.0, None)
_GH_TTL_SEC = 1800.0

GITHUB_RELEASES_API = "https://api.github.com/repos/diankourenxia/tokenspring/releases?per_page=8"
DOWNLOAD_STATS_FILENAME = "download-stats.json"


def _download_stats_path() -> Path:
    return pool_store.DATA_DIR / DOWNLOAD_STATS_FILENAME


def _load_download_doc() -> dict[str, Any]:
    p = _download_stats_path()
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("totalLocalDownloads", 0)
                d.setdefault("byItem", {})
                d.setdefault("byChannel", {})
                d.setdefault("recent", [])
                return d
        except Exception:
            pass
    return {
        "schemaVersion": 1,
        "totalLocalDownloads": 0,
        "byItem": {},
        "byChannel": {},
        "recent": [],
    }


def record_download(item: str, *, channel: str = "local", platform: str = "web") -> dict[str, Any]:
    """Increment sanitized download counter (reports, SVG cards, installers, SDKs)."""
    clean_item = str(item or "unknown").strip()[:64] or "unknown"
    clean_chan = str(channel or "local").strip()[:32] or "local"
    clean_plat = str(platform or "web").strip()[:32] or "web"
    with _LOCK:
        doc = _load_download_doc()
        doc["totalLocalDownloads"] = int(doc.get("totalLocalDownloads") or 0) + 1
        by_item = doc.setdefault("byItem", {})
        by_item[clean_item] = int(by_item.get(clean_item) or 0) + 1
        by_chan = doc.setdefault("byChannel", {})
        by_chan[clean_chan] = int(by_chan.get(clean_chan) or 0) + 1
        recent = list(doc.get("recent") or [])
        recent.append({
            "ts": pool_store.iso_now(),
            "item": clean_item,
            "channel": clean_chan,
            "platform": clean_plat,
        })
        doc["recent"] = recent[-40:]
        pool_store._atomic_write(_download_stats_path(), doc)
    return get_download_stats(fetch_github=False)


def fetch_github_release_downloads(*, force: bool = False, timeout: float = 5.0) -> dict[str, Any]:
    """Fetch public GitHub Release asset download counts with 30-minute cache & offline fallback."""
    global _GH_CACHE
    now = time.time()
    if not force and _GH_CACHE[1] is not None and (now - _GH_CACHE[0]) < _GH_TTL_SEC:
        return dict(_GH_CACHE[1])

    fallback = dict(_GH_CACHE[1]) if _GH_CACHE[1] is not None else {
        "ok": False,
        "totalDownloads": 0,
        "latestTag": "",
        "assets": [],
        "fetchedAt": "",
    }
    try:
        req = urllib.request.Request(
            GITHUB_RELEASES_API,
            headers={
                "User-Agent": "TokenSpring-Analytics/1.4",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            releases = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if not isinstance(releases, list):
            return fallback
        total_dl = 0
        latest_tag = ""
        assets_out: list[dict[str, Any]] = []
        for idx, rel in enumerate(releases):
            if not isinstance(rel, dict):
                continue
            tag = str(rel.get("tag_name") or "")
            if idx == 0:
                latest_tag = tag
            for a in rel.get("assets") or []:
                if not isinstance(a, dict):
                    continue
                cnt = int(a.get("download_count") or 0)
                total_dl += cnt
                assets_out.append({
                    "tag": tag,
                    "name": str(a.get("name") or ""),
                    "downloads": cnt,
                    "sizeBytes": int(a.get("size") or 0),
                    "url": str(a.get("browser_download_url") or ""),
                })
        assets_out.sort(key=lambda x: (-x["downloads"], x["name"]))
        res = {
            "ok": True,
            "totalDownloads": total_dl,
            "latestTag": latest_tag,
            "assets": assets_out[:12],
            "fetchedAt": pool_store.iso_now(),
        }
        _GH_CACHE = (now, res)
        return dict(res)
    except Exception:
        return fallback


def get_download_stats(*, fetch_github: bool = True, force_github: bool = False) -> dict[str, Any]:
    with _LOCK:
        doc = _load_download_doc()
    gh = fetch_github_release_downloads(force=force_github) if fetch_github else (
        dict(_GH_CACHE[1]) if _GH_CACHE[1] is not None else {"ok": False, "totalDownloads": 0, "latestTag": "", "assets": [], "fetchedAt": ""}
    )
    local_total = int(doc.get("totalLocalDownloads") or 0)
    gh_total = int(gh.get("totalDownloads") or 0)
    return {
        "totalDownloads": gh_total + local_total,
        "githubReleaseDownloads": gh_total,
        "localExportDownloads": local_total,
        "latestReleaseTag": str(gh.get("latestTag") or ""),
        "releaseAssets": list(gh.get("assets") or []),
        "byItem": dict(doc.get("byItem") or {}),
        "byChannel": dict(doc.get("byChannel") or {}),
        "recent": list(reversed(doc.get("recent") or []))[:15],
        "githubFetchedAt": str(gh.get("fetchedAt") or ""),
    }


def normalize_client_name(headers: Any = None, explicit: str = "") -> str:
    """Derive a clean, PII-free caller client label from HTTP headers."""
    raw = str(explicit or "").strip()
    if not raw and headers is not None:
        raw = str(headers.get("X-Client-Name") or headers.get("x-client-name") or "").strip()
    if not raw and headers is not None:
        ua = str(headers.get("User-Agent") or headers.get("user-agent") or "").strip()
        low = ua.lower()
        if "claude" in low:
            return "Claude Code"
        if "codex" in low:
            return "Codex CLI"
        if "opencode" in low:
            return "OpenCode"
        if "cursor" in low:
            return "Cursor"
        if "windsurf" in low:
            return "Windsurf"
        if "cline" in low:
            return "Cline"
        if "openai/python" in low or "python-urllib" in low or "python-httpx" in low or "python-requests" in low:
            return "Python / SDK"
        if "node" in low or "undici" in low or "openai/js" in low:
            return "Node / SDK"
        if "curl" in low:
            return "curl / CLI"
        if "mozilla" in low or "safari" in low or "chrome" in low:
            return "Web 控制台"
        if ua:
            return ua.split("/")[0][:24]
    return raw[:28] if raw else "Local Gateway"


def _iter_log_records() -> list[dict[str, Any]]:
    p = pool_store.LOGS_PATH
    if not p.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        with p.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        out.append(obj)
                except Exception:
                    continue
    except Exception:
        return []
    return out


def compute_call_analytics(*, days: int = 7, include_github: bool = True) -> dict[str, Any]:
    """Aggregate call counts, tokens, latency, success rate, cost savings, and breakdowns."""
    try:
        days_int = int(days)
    except Exception:
        days_int = 7
    if days_int not in (0, 1, 7, 30, 90):
        days_int = max(0, min(90, days_int))

    p = pool_store.LOGS_PATH
    st = p.stat() if p.is_file() else None
    cache_key = (st.st_mtime if st else 0.0, st.st_size if st else 0, days_int)

    with _LOCK:
        cached = _ANALYTICS_CACHE.get(cache_key)
    if cached is not None:
        res = dict(cached)
        res["downloads"] = get_download_stats(fetch_github=include_github)
        res["agentQuotas"] = agent_quotas.get_agent_pool_summary()
        return res

    now_dt = datetime.now().astimezone()
    cutoff_day = ""
    if days_int > 0:
        cutoff_day = (now_dt - timedelta(days=days_int - 1)).strftime("%Y-%m-%d")

    records = _iter_log_records()
    all_calls = len(records)
    all_tokens = 0

    tot_calls = 0
    ok_calls = 0
    fail_calls = 0
    tot_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    failovers = 0
    latencies: list[int] = []

    daily_map: dict[str, dict[str, Any]] = {}
    prov_map: dict[str, dict[str, Any]] = {}
    model_map: dict[str, dict[str, Any]] = {}
    source_map: dict[str, dict[str, Any]] = {}
    route_map: dict[str, dict[str, Any]] = {}
    client_map: dict[str, dict[str, Any]] = {}

    for r in records:
        t_tok = int(r.get("totalTokens") or 0)
        all_tokens += t_tok
        day = str(r.get("ts") or "")[:10]
        if cutoff_day and day and day < cutoff_day:
            continue

        tot_calls += 1
        ok = bool(r.get("ok"))
        if ok:
            ok_calls += 1
        else:
            fail_calls += 1
        p_tok = int(r.get("promptTokens") or 0)
        c_tok = int(r.get("completionTokens") or 0)
        tot_tokens += t_tok
        prompt_tokens += p_tok
        completion_tokens += c_tok
        failovers += int(r.get("failoverCount") or 0)
        lat = int(r.get("latencyMs") or 0)
        if ok and 0 < lat < 180_000:
            latencies.append(lat)

        if day:
            drow = daily_map.setdefault(day, {"day": day, "calls": 0, "okCalls": 0, "tokens": 0})
            drow["calls"] += 1
            if ok:
                drow["okCalls"] += 1
            drow["tokens"] += t_tok

        pid = str(r.get("providerId") or "unknown")
        preset = pool_store.PRESET_BY_ID.get(pid) or {}
        pname = str(preset.get("name") or pid)
        prow = prov_map.setdefault(pid, {"providerId": pid, "name": pname, "calls": 0, "okCalls": 0, "tokens": 0, "_latSum": 0, "_latCnt": 0})
        prow["calls"] += 1
        if ok:
            prow["okCalls"] += 1
            if 0 < lat < 180_000:
                prow["_latSum"] += lat
                prow["_latCnt"] += 1
        prow["tokens"] += t_tok

        mod = str(r.get("actualModel") or r.get("requestedModel") or "unknown")
        mrow = model_map.setdefault(mod, {"model": mod, "calls": 0, "okCalls": 0, "tokens": 0, "_latSum": 0, "_latCnt": 0})
        mrow["calls"] += 1
        if ok:
            mrow["okCalls"] += 1
            if 0 < lat < 180_000:
                mrow["_latSum"] += lat
                mrow["_latCnt"] += 1
        mrow["tokens"] += t_tok

        src = str(r.get("source") or "gateway")
        srow = source_map.setdefault(src, {"source": src, "calls": 0, "okCalls": 0, "tokens": 0})
        srow["calls"] += 1
        if ok:
            srow["okCalls"] += 1
        srow["tokens"] += t_tok

        req_m = str(r.get("requestedModel") or "auto:free")
        route_key = req_m if req_m.startswith("auto:") else ("explicit" if "::" in req_m else "direct")
        rrow = route_map.setdefault(route_key, {"route": route_key, "calls": 0, "okCalls": 0, "tokens": 0})
        rrow["calls"] += 1
        if ok:
            rrow["okCalls"] += 1
        rrow["tokens"] += t_tok

        cli = str(r.get("client") or ("批量并发" if src == "batch" else ("试调台" if src == "playground" else ("MCP 工具" if src == "mcp" else "Gateway"))))
        crow = client_map.setdefault(cli, {"client": cli, "calls": 0, "okCalls": 0, "tokens": 0})
        crow["calls"] += 1
        if ok:
            crow["okCalls"] += 1
        crow["tokens"] += t_tok

    # Reference blended value: $3 / 1M tokens (~¥21.6 / 1M)
    est_usd = round((tot_tokens / 1_000_000.0) * 3.0, 2)
    est_cny = round(est_usd * 7.2, 2)
    all_saved_cny = round((all_tokens / 1_000_000.0) * 3.0 * 7.2, 2)

    latencies.sort()
    avg_lat = int(round(sum(latencies) / len(latencies))) if latencies else 0
    p95_lat = latencies[int(0.95 * (len(latencies) - 1))] if latencies else 0
    succ_rate = round((ok_calls / tot_calls) * 100.0, 1) if tot_calls else 0.0

    # Build continuous daily trend series
    trend_days = days_int if (0 < days_int <= 30) else 14
    trend: list[dict[str, Any]] = []
    for offset in range(trend_days - 1, -1, -1):
        dstr = (now_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        d = daily_map.get(dstr) or {"day": dstr, "calls": 0, "okCalls": 0, "tokens": 0}
        d_cny = round((d["tokens"] / 1_000_000.0) * 3.0 * 7.2, 2)
        trend.append({
            "day": dstr,
            "label": dstr[5:],
            "calls": int(d["calls"]),
            "okCalls": int(d["okCalls"]),
            "tokens": int(d["tokens"]),
            "savedCny": d_cny,
        })

    by_provider = []
    for v in sorted(prov_map.values(), key=lambda x: (-x["calls"], -x["tokens"]))[:14]:
        by_provider.append({
            "providerId": v["providerId"],
            "name": v["name"],
            "calls": v["calls"],
            "okCalls": v["okCalls"],
            "successRate": round((v["okCalls"] / v["calls"]) * 100.0, 1) if v["calls"] else 0.0,
            "tokens": v["tokens"],
            "tokensLabel": pool_store.format_tokens_zh(v["tokens"]),
            "avgLatencyMs": int(round(v["_latSum"] / v["_latCnt"])) if v["_latCnt"] else 0,
        })

    by_model = []
    for v in sorted(model_map.values(), key=lambda x: (-x["calls"], -x["tokens"]))[:14]:
        qi = model_quality.classify_model(v["model"])
        by_model.append({
            "model": v["model"],
            "tier": qi["tier"],
            "calls": v["calls"],
            "okCalls": v["okCalls"],
            "successRate": round((v["okCalls"] / v["calls"]) * 100.0, 1) if v["calls"] else 0.0,
            "tokens": v["tokens"],
            "tokensLabel": pool_store.format_tokens_zh(v["tokens"]),
            "avgLatencyMs": int(round(v["_latSum"] / v["_latCnt"])) if v["_latCnt"] else 0,
        })

    by_source = sorted(source_map.values(), key=lambda x: -x["calls"])
    by_route = sorted(route_map.values(), key=lambda x: -x["calls"])[:10]
    by_client = sorted(client_map.values(), key=lambda x: -x["calls"])[:10]

    result = {
        "ok": True,
        "generatedAt": pool_store.iso_now(),
        "days": days_int,
        "summary": {
            "totalCalls": tot_calls,
            "okCalls": ok_calls,
            "failCalls": fail_calls,
            "successRate": succ_rate,
            "totalTokens": tot_tokens,
            "totalTokensLabel": pool_store.format_tokens_zh(tot_tokens),
            "promptTokens": prompt_tokens,
            "completionTokens": completion_tokens,
            "avgLatencyMs": avg_lat,
            "p95LatencyMs": p95_lat,
            "failoverRescues": failovers,
            "estSavedUsd": est_usd,
            "estSavedCny": est_cny,
            "allTimeCalls": all_calls,
            "allTimeTokens": all_tokens,
            "allTimeTokensLabel": pool_store.format_tokens_zh(all_tokens),
            "allTimeSavedCny": all_saved_cny,
        },
        "dailyTrend": trend,
        "byProvider": by_provider,
        "byModel": by_model,
        "bySource": by_source,
        "byRoute": by_route,
        "byClient": by_client,
    }

    with _LOCK:
        if len(_ANALYTICS_CACHE) > 8:
            _ANALYTICS_CACHE.clear()
        _ANALYTICS_CACHE[cache_key] = dict(result)

    result["downloads"] = get_download_stats(fetch_github=include_github)
    result["agentQuotas"] = agent_quotas.get_agent_pool_summary()
    return result


def export_call_stats(*, fmt: str = "csv", days: int = 7) -> tuple[bytes, str, str]:
    """Generate sanitized downloadable CSV / JSON / Markdown stats report (zero plaintext keys)."""
    clean_fmt = str(fmt or "csv").strip().lower()
    if clean_fmt not in ("csv", "json", "md", "markdown"):
        clean_fmt = "csv"
    days_int = int(days) if str(days).isdigit() else 7
    day_tag = datetime.now().strftime("%Y%m%d")
    win_tag = "all" if days_int == 0 else f"{days_int}d"

    if clean_fmt == "csv":
        record_download("stats-csv", channel="export", platform="web")
        cutoff = ""
        if days_int > 0:
            cutoff = (datetime.now().astimezone() - timedelta(days=days_int - 1)).strftime("%Y-%m-%d")
        buf = io.StringIO()
        buf.write("\ufeff")  # UTF-8 BOM for Excel Chinese support
        w = csv.writer(buf)
        w.writerow(["ts", "source", "client", "requestedModel", "providerId", "actualModel", "ok", "status", "latencyMs", "promptTokens", "completionTokens", "totalTokens", "failoverCount"])
        for r in _iter_log_records():
            d = str(r.get("ts") or "")[:10]
            if cutoff and d and d < cutoff:
                continue
            w.writerow([
                r.get("ts") or "",
                r.get("source") or "gateway",
                r.get("client") or "",
                r.get("requestedModel") or "",
                r.get("providerId") or "",
                r.get("actualModel") or "",
                "1" if r.get("ok") else "0",
                int(r.get("status") or 0),
                int(r.get("latencyMs") or 0),
                int(r.get("promptTokens") or 0),
                int(r.get("completionTokens") or 0),
                int(r.get("totalTokens") or 0),
                int(r.get("failoverCount") or 0),
            ])
        return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", f"tokenspring-calls-{win_tag}-{day_tag}.csv"

    data = compute_call_analytics(days=days_int, include_github=True)
    if clean_fmt == "json":
        record_download("stats-json", channel="export", platform="web")
        data["downloads"] = get_download_stats(fetch_github=False)
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        return body, "application/json; charset=utf-8", f"tokenspring-stats-{win_tag}-{day_tag}.json"

    record_download("stats-md", channel="export", platform="web")
    s = data["summary"]
    dl = data["downloads"]
    ag = data["agentQuotas"]
    lines = [
        f"# 算力泉 TokenSpring · 调用与下载统计报表（{'全部历史' if days_int == 0 else f'近 {days_int} 天'}）",
        f"> 生成时间：{data['generatedAt']}",
        "",
        "## 核心指标",
        f"- **窗口调用次数**：{s['totalCalls']:,} 次（成功 {s['okCalls']:,} 次，成功率 **{s['successRate']}%**）",
        f"- **窗口免费 Token**：{s['totalTokens']:,}（{s['totalTokensLabel']}），估算省钱 **¥{s['estSavedCny']}**（≈ ${s['estSavedUsd']}）",
        f"- **平均延迟 / P95**：{s['avgLatencyMs']}ms / {s['p95LatencyMs']}ms · 自动容灾切号 {s['failoverRescues']} 次",
        f"- **历史累计**：{s['allTimeCalls']:,} 次调用 · {s['allTimeTokensLabel']} Token · 省 ¥{s['allTimeSavedCny']}",
        f"- **本机 Agent 免费池**：{ag['enabledCount']} 个已启用 · {ag['agentPoolTokensLabel']}",
        f"- **发布与报表下载**：总计 **{dl['totalDownloads']}** 次（GitHub Releases {dl['githubReleaseDownloads']} + 本机导出 {dl['localExportDownloads']}）",
        "",
        "## 平台调用排行（Top 10）",
        "| 平台 | 调用次数 | 成功率 | Token 用量 | 平均延迟 |",
        "|------|----------|--------|------------|----------|",
    ]
    for p in data["byProvider"][:10]:
        lines.append(f"| {p['name']} | {p['calls']:,} | {p['successRate']}% | {p['tokensLabel']} | {p['avgLatencyMs']}ms |")
    lines.extend([
        "",
        "## 模型调用排行（Top 10）",
        "| 模型 | 分级 | 调用次数 | Token 用量 | 平均延迟 |",
        "|------|------|----------|------------|----------|",
    ])
    for m in data["byModel"][:10]:
        lines.append(f"| `{m['model']}` | {m['tier']} | {m['calls']:,} | {m['tokensLabel']} | {m['avgLatencyMs']}ms |")
    return ("\n".join(lines) + "\n").encode("utf-8"), "text/markdown; charset=utf-8", f"tokenspring-stats-{win_tag}-{day_tag}.md"

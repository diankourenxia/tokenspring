#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Daily-Reset Free Quota Harvester (日清零清仓批处理)
==========================================================================
Runs nightly (e.g. 20:30 Asia/Shanghai) to productively convert leftover
`daily_reset` free quota into durable assets BEFORE midnight reset:
  1. Distills unread high-score AI short-drama tutorials in `drama-learning`
     into structured Markdown study notes.
  2. Backfills comedy briefs (`hook3s` / `conflict` / `twist` / `premise`) for
     high-score historical everyday Chinese sitcom hotspots and exports
     `comedy-briefs-all.md`.

Safety guarantees:
  - Strictly uses virtual route `auto:daily-free` (`priority="low"`), which
    ONLY routes to `daily_reset` free channels and NEVER touches expiring grants
    or paid balances.
  - Checks remaining healthy `daily_reset` pool percentage before every item/batch
    and stops early when remaining capacity drops below `--min-remaining-pct`.
  - Uses file lock `/tmp/tokenspring_daily_harvester.lock` to prevent overlap.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
WODEAPP_ROOT = ROOT.parent.parent
TOKENSPRING_URL = os.environ.get("TOKENSPRING_URL", "http://127.0.0.1:8789").rstrip("/")
LOCK_PATH = Path("/tmp/tokenspring_daily_harvester.lock")
LOG_JSONL = Path.home() / ".tokenspring" / "daily-harvester.jsonl"
SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def now_iso() -> str:
    return dt.datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


def _check_daily_reset_budget(min_remaining_pct: float) -> tuple[bool, int, int, float, list[str]]:
    """Return (ok_to_continue, remaining, limit, remaining_pct, healthy_providers)."""
    try:
        with _NO_PROXY.open(f"{TOKENSPRING_URL}/api/accounts", timeout=6) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return False, 0, 0, 0.0, []

    used = 0
    limit = 0
    healthy_provs: list[str] = []
    for a in data.get("accounts") or []:
        if not a.get("inPool"):
            continue
        if a.get("quotaResetTier") != "daily_reset":
            continue
        if a.get("effectiveStatus") != "healthy":
            continue
        lim = max(0, int(a.get("dailyLimit") or 0))
        usd = max(0, int(a.get("usedToday") or 0))
        limit += lim
        used += usd
        healthy_provs.append(str(a.get("providerId") or ""))

    if limit <= 0 or not healthy_provs:
        return False, 0, limit, 0.0, healthy_provs
    remaining = max(0, limit - used)
    rem_pct = (remaining / limit) * 100.0
    return (rem_pct >= min_remaining_pct), remaining, limit, round(rem_pct, 2), healthy_provs


def _export_all_comedy_briefs(archive: dict[str, dict[str, Any]], out_path: Path) -> int:
    briefed = [
        v
        for v in archive.values()
        if isinstance(v.get("comedyBrief"), dict) and str(v["comedyBrief"].get("hook3s") or "").strip()
    ]
    briefed.sort(key=lambda x: (-int(x.get("peakScore") or 0), str(x.get("lastSeenAt") or "")))
    lines = [
        "# 情景喜剧 · 全库已提炼梗概卡总汇（TokenSpring 日清零自动产出）",
        "",
        f"> 更新时间：{now_iso()} ｜ 累计梗概卡：**{len(briefed)} 张**（按峰值分降序）",
        "",
    ]
    for idx, it in enumerate(briefed, 1):
        b = it["comedyBrief"]
        trks = "、".join(it.get("tracks") or [])
        lines.extend([
            f"### {idx}. {it.get('title','')}（{it.get('peakScore',0)}分 · {trks}）",
            f"- **3秒钩子**：{b.get('hook3s','')}",
            f"- **反差冲突**：{b.get('conflict','')}",
            f"- **反转包袱**：{b.get('twist','')}",
            f"- **单集梗概**：{b.get('premise','')}",
            f"- *来源：{b.get('model','auto:daily-free')} · 首次入库 {it.get('firstSeenDate','')}*",
            "",
        ])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return len(briefed)


def run_tutorials_harvest(
    max_tutorials: int,
    min_remaining_pct: float,
    dry_run: bool,
) -> dict[str, Any]:
    os.environ["TOKENSPRING_STUDY_ROUTES"] = "auto:daily-free"
    radar_dir = str(WODEAPP_ROOT / "projects" / "social-ops" / "scripts")
    if radar_dir not in sys.path:
        sys.path.insert(0, radar_dir)
    import drama_learning_radar as dlr  # type: ignore

    lib = dlr.load_library()
    items = lib.get("items") or []
    pref_plats = {"github", "bilibili_article", "bilibili", "youtube"}
    candidates = [x for x in items if not x.get("studyNotePath")]
    candidates.sort(
        key=lambda x: (
            1 if x.get("platform") in pref_plats else 0,
            int(x.get("qualityScore") or 0),
        ),
        reverse=True,
    )
    selected = candidates[: max(0, int(max_tutorials))]
    if dry_run:
        return {
            "pendingTotal": len(candidates),
            "planned": len(selected),
            "processed": 0,
            "aiDistilled": 0,
            "stoppedEarly": False,
            "sampleIds": [str(x.get("id") or "") for x in selected[:5]],
        }

    processed = 0
    ai_distilled = 0
    stopped_early = False
    for it in selected:
        ok_budget, rem, lim, rem_pct, _ = _check_daily_reset_budget(min_remaining_pct)
        if not ok_budget:
            stopped_early = True
            print(f"[harvester] 教程拆课提前收兵：日清零余量 {rem}/{lim} ({rem_pct}%) < {min_remaining_pct}%", flush=True)
            break
        try:
            res = dlr._study_single_item(it, lib)
            if res.get("ok"):
                processed += 1
                if res.get("aiDistilledModel"):
                    ai_distilled += 1
                print(
                    f"[harvester] 拆课完成 ({processed}/{len(selected)}) {it.get('id')} · "
                    f"AI={res.get('aiDistilledModel') or '降级'} · {str(it.get('title'))[:32]}",
                    flush=True,
                )
        except Exception as exc:
            print(f"[harvester] 拆课跳过 {it.get('id')}: {exc}", flush=True)
        time.sleep(2.0)

    return {
        "pendingTotal": len(candidates),
        "planned": len(selected),
        "processed": processed,
        "aiDistilled": ai_distilled,
        "stoppedEarly": stopped_early,
    }


def run_sitcom_harvest(
    max_batches: int,
    min_remaining_pct: float,
    dry_run: bool,
) -> dict[str, Any]:
    os.environ["TOKENSPRING_SITCOM_ROUTES"] = "auto:daily-free"
    common_dir = str(WODEAPP_ROOT / "短剧" / "通用")
    if common_dir not in sys.path:
        sys.path.insert(0, common_dir)
    import sitcom_hotspot_sink as shs  # type: ignore

    archive_path = shs.ARCHIVE_PATH
    archive = shs.load_archive(archive_path)
    all_ranked = sorted(
        archive.values(),
        key=lambda x: (-int(x.get("peakScore") or 0), str(x.get("lastSeenAt") or "")),
    )
    pending = [
        x
        for x in all_ranked
        if not isinstance(x.get("comedyBrief"), dict) or not str(x["comedyBrief"].get("hook3s") or "").strip()
    ]
    all_briefs_md = shs.DATA_DIR / "comedy-briefs-all.md"

    if dry_run:
        return {
            "archiveTotal": len(archive),
            "pendingTotal": len(pending),
            "plannedBatches": max(0, int(max_batches)),
            "batchesRun": 0,
            "enriched": 0,
            "stoppedEarly": False,
        }

    batches_run = 0
    enriched_total = 0
    stopped_early = False
    for b_idx in range(1, max(0, int(max_batches)) + 1):
        ok_budget, rem, lim, rem_pct, _ = _check_daily_reset_budget(min_remaining_pct)
        if not ok_budget:
            stopped_early = True
            print(f"[harvester] 喜剧补卡提前收兵：日清零余量 {rem}/{lim} ({rem_pct}%) < {min_remaining_pct}%", flush=True)
            break
        n = shs._enrich_comedy_briefs(
            all_ranked,
            archive,
            max_new=6,
            scan_pool=len(all_ranked),
            routes=("auto:daily-free",),
        )
        batches_run += 1
        if n <= 0:
            print(f"[harvester] 喜剧补卡第 {b_idx} 批返回 0，提前结束。", flush=True)
            break
        enriched_total += n
        # Persist incrementally after each batch so progress is never lost
        archive_path.write_text(
            json.dumps(
                {"updatedAt": now_iso(), "total": len(archive), "items": archive},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"[harvester] 喜剧补卡完成 ({b_idx}/{max_batches}) +{n} 张（累计 +{enriched_total} 张）", flush=True)
        time.sleep(2.0)

    total_briefed = _export_all_comedy_briefs(archive, all_briefs_md)
    return {
        "archiveTotal": len(archive),
        "pendingTotal": len(pending),
        "plannedBatches": max(0, int(max_batches)),
        "batchesRun": batches_run,
        "enriched": enriched_total,
        "totalBriefed": total_briefed,
        "exportPath": str(all_briefs_md),
        "stoppedEarly": stopped_early,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harvest leftover TokenSpring daily_reset free quota")
    ap.add_argument("--max-tutorials", type=int, default=15)
    ap.add_argument("--max-sitcom-batches", type=int, default=10)
    ap.add_argument("--min-remaining-pct", type=float, default=15.0)
    ap.add_argument("--only", choices=["all", "tutorials", "sitcom"], default="all")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = LOCK_PATH.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fh.write(f"{os.getpid()} {now_iso()}\n")
        lock_fh.flush()
    except BlockingIOError:
        lock_fh.close()
        print("[harvester] 已有清仓任务在运行，跳过本次触发。", flush=True)
        return 0

    try:
        started_at = now_iso()
        ok_b, rem_before, lim_before, pct_before, healthy_provs = _check_daily_reset_budget(args.min_remaining_pct)
        print(
            f"[harvester] 启动 ({args.only}, dry_run={args.dry_run}) · "
            f"健康日清零通道={healthy_provs} · 余量={rem_before}/{lim_before} ({pct_before}%)",
            flush=True,
        )
        tut_res: dict[str, Any] = {}
        sit_res: dict[str, Any] = {}

        if not ok_b and not args.dry_run:
            print(f"[harvester] 日清零余量不足或无健康通道（门槛 {args.min_remaining_pct}%），直接结束。", flush=True)
        else:
            if args.only in ("all", "tutorials"):
                tut_res = run_tutorials_harvest(args.max_tutorials, args.min_remaining_pct, args.dry_run)
            if args.only in ("all", "sitcom"):
                sit_res = run_sitcom_harvest(args.max_sitcom_batches, args.min_remaining_pct, args.dry_run)

        _, rem_after, lim_after, pct_after, _ = _check_daily_reset_budget(args.min_remaining_pct)
        rec = {
            "startedAt": started_at,
            "finishedAt": now_iso(),
            "only": args.only,
            "dryRun": args.dry_run,
            "healthyProviders": healthy_provs,
            "before": {"remaining": rem_before, "limit": lim_before, "remainingPct": pct_before},
            "after": {"remaining": rem_after, "limit": lim_after, "remainingPct": pct_after},
            "tutorials": tut_res,
            "sitcom": sit_res,
        }
        if not args.dry_run:
            LOG_JSONL.parent.mkdir(parents=True, exist_ok=True)
            with LOG_JSONL.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

        print(
            f"[harvester] 完成：拆课 {tut_res.get('processed', 0)} 篇（AI提炼 {tut_res.get('aiDistilled', 0)}），"
            f"喜剧补卡 {sit_res.get('enriched', 0)} 张（总汇 {sit_res.get('totalBriefed', '-')} 张）；"
            f"日清零余量 {rem_before} -> {rem_after}/{lim_after} ({pct_after}%)。",
            flush=True,
        )
        return 0
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())

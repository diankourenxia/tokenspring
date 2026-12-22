#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Daily Quota Utilization Review CLI
=========================================================
Thin CLI wrapper around `daily_review.py` so cron/sidecar automations and
terminal users can generate or inspect daily utilization reports directly.

Usage:
  python3 scripts/daily_review.py                    # review today & save MD
  python3 scripts/daily_review.py --date 2026-12-22
  python3 scripts/daily_review.py --json --no-save
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import daily_review  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate TokenSpring daily utilization review")
    ap.add_argument("--date", default="", help="Target date YYYY-MM-DD (default: today Asia/Shanghai)")
    ap.add_argument("--json", action="store_true", help="Output structured JSON instead of Markdown")
    ap.add_argument("--no-save", action="store_true", help="Do not write Markdown report to data/daily-reviews/")
    args = ap.parse_args()

    res = daily_review.generate_daily_review(
        args.date or None,
        save=not args.no_save,
        in_process=False,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(res["markdown"])
        if res.get("savedPath"):
            print(f"[SAVED] {res['savedPath']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

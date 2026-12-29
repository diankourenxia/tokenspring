#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Scheduled Continuous Free Model & Provider Hunter
========================================================================
Runs twice daily via launchd (`com.tokenspring.free-model-hunter`) or on demand:
  1. Refreshes the full-web free-quota radar (if installed)
  2. Runs TokenSpring `discovery_engine.run_discovery_cycle(...)` (via live
     gateway `/api/discovery/run` when online, else in-process fallback)
  3. Automatically verifies & merges newly released free models onto connected
     channels, auto-enrolls live-verified keyless free providers, and writes a
     daily Markdown digest under `data/discovery-digests/YYYY-MM-DD.md`.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TOKENSPRING_URL = os.environ.get("TOKENSPRING_URL", "http://127.0.0.1:8789").rstrip("/")
LOCK_PATH = Path("/tmp/tokenspring_free_model_hunter.lock")
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _call_live_gateway(payload: dict) -> dict | None:
    try:
        req = urllib.request.Request(
            f"{TOKENSPRING_URL}/api/discovery/run",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _NO_PROXY.open(req, timeout=180) as r:
            if r.status == 200:
                return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Continuous Free Model & Provider Hunter for TokenSpring")
    ap.add_argument("--no-sync", action="store_true", help="Skip connected-account model sync")
    ap.add_argument("--no-probe", action="store_true", help="Skip live probing candidate models")
    ap.add_argument("--no-auto-enroll", action="store_true", help="Disable auto-enrollment of keyless providers")
    ap.add_argument("--refresh-radar", action="store_true", help="Also force a fresh 10-source radar scan first")
    args = ap.parse_args()

    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = LOCK_PATH.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        print("[free-model-hunter] 已有发掘任务在运行，跳过本次触发。", flush=True)
        return 0

    try:
        if args.refresh_radar:
            try:
                import radar_bridge

                radar_bridge.trigger_radar_scan(use_ai=False)
            except Exception as exc:
                print(f"[free-model-hunter] 雷达刷新跳过: {exc}", flush=True)

        payload = {
            "syncConnected": not args.no_sync,
            "probeNewModels": not args.no_probe,
            "autoEnrollKeyless": not args.no_auto_enroll,
            "saveDigest": True,
        }
        rep = _call_live_gateway(payload)
        if isinstance(rep, dict) and rep.get("busy"):
            # Another in-gateway discovery cycle is already running; wait for it to finish cleanly
            for _ in range(30):
                time.sleep(3.0)
                try:
                    with _NO_PROXY.open(f"{TOKENSPRING_URL}/api/discovery/status", timeout=8) as r:
                        st_rep = json.loads(r.read().decode("utf-8", errors="replace"))
                    if st_rep.get("scannedAt") and not st_rep.get("empty"):
                        rep = st_rep
                        break
                except Exception:
                    continue
        if rep is None:
            import discovery_engine

            rep = discovery_engine.run_discovery_cycle(
                sync_connected=payload["syncConnected"],
                probe_new_models=payload["probeNewModels"],
                auto_enroll_keyless=payload["autoEnrollKeyless"],
                save_digest=True,
            )
        elif not rep.get("digestPath") and rep.get("scannedAt"):
            import discovery_engine

            ddir = discovery_engine._digests_dir()
            ddir.mkdir(parents=True, exist_ok=True)
            dp = ddir / f"{discovery_engine.pool_store.today_key()}.md"
            dp.write_text(discovery_engine.render_discovery_markdown(rep), encoding="utf-8")
            rep["digestPath"] = str(dp)

        s = rep.get("summary") or {}
        print(
            f"[free-model-hunter] ok={rep.get('ok')} scannedAt={rep.get('scannedAt')} "
            f"universe={s.get('universeProviders', 0)} "
            f"addedModels={s.get('connectedModelAdditionsCount', 0)} "
            f"keylessEnrolled={s.get('keylessAutoEnrolledCount', 0)} "
            f"cnOpps={s.get('cnOpportunityCount', 0)} globalNoCardOpps={s.get('globalNoCardOpportunityCount', 0)} "
            f"digest={rep.get('digestPath', '-')}",
            flush=True,
        )
        return 0 if rep.get("ok") else 1
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())

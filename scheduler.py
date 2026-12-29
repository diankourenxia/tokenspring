#!/usr/bin/env python3
"""
TokenSpring · 算力泉 — Zero-Dependency Priority Scheduler & Congestion Controller
=================================================================================
Prevents multi-project traffic bursts from stampeding a single free-tier channel
or starving interactive Agent/chat sessions during heavy batch jobs:

1. Global priority admission gate (high > normal > low) with backpressure (429 + Retry-After).
   - Interactive traffic (Claude Code `/v1/messages`, `auto:agent`, normal chat) jumps ahead
     of background batch workers and reserves headroom (`maxGlobalInFlight - maxBatchInFlight`).
2. Per-channel in-flight concurrency tracking & load-aware sorting so bursts fan out evenly
   across all healthy free providers instead of triggering thundering-herd 429s.
3. Local 60-second sliding-window RPM pre-throttling derived from each provider's `rpmLimit`
   (with a 10% safety buffer) to avoid upstream 429s before requests even leave localhost.
4. Global bounded batch-job queue (`maxConcurrentBatchJobs`) so simultaneous batch jobs from
   multiple local projects queue cleanly instead of spawning unbounded thread pools.
"""
from __future__ import annotations

import collections
import heapq
import itertools
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

PRIORITY_HIGH = 0
PRIORITY_NORMAL = 1
PRIORITY_LOW = 2

_PRIORITY_TO_INT = {
    "high": PRIORITY_HIGH,
    "urgent": PRIORITY_HIGH,
    "interactive": PRIORITY_HIGH,
    "0": PRIORITY_HIGH,
    "normal": PRIORITY_NORMAL,
    "default": PRIORITY_NORMAL,
    "1": PRIORITY_NORMAL,
    "low": PRIORITY_LOW,
    "batch": PRIORITY_LOW,
    "background": PRIORITY_LOW,
    "2": PRIORITY_LOW,
}
_INT_TO_PRIORITY = {
    PRIORITY_HIGH: "high",
    PRIORITY_NORMAL: "normal",
    PRIORITY_LOW: "low",
}

# Default per-account concurrent in-flight request caps (tuned for free-tier stability)
PROVIDER_DEFAULT_CONCURRENCY: dict[str, int] = {
    "volcengine-ark": 3,
    "dashscope": 3,
    "tencent-tokenhub": 3,
    "siliconflow": 3,
    "groq": 3,
    "nvidia-nim": 3,
    "modelscope": 2,
    "openrouter": 2,
    "gemini": 2,
    "zhipu": 2,
    "mistral": 2,
    "cerebras": 2,
    "cloudflare-ai": 2,
    "kilo-code": 2,
    "ovhcloud-ai-endpoints": 2,
    "opencode-zen": 2,
    "deepseek": 4,
    "moonshot": 4,
}


def normalize_priority(raw: str | int | None, *, default: str = "normal") -> tuple[int, str]:
    if isinstance(raw, int) and raw in _INT_TO_PRIORITY:
        return raw, _INT_TO_PRIORITY[raw]
    key = str(raw or "").strip().lower()
    if key in _PRIORITY_TO_INT:
        p_int = _PRIORITY_TO_INT[key]
        return p_int, _INT_TO_PRIORITY[p_int]
    d_int = _PRIORITY_TO_INT.get(default, PRIORITY_NORMAL)
    return d_int, _INT_TO_PRIORITY[d_int]


def infer_request_priority(
    *,
    header_priority: str | None = None,
    requested_model: str = "",
    source_tag: str = "gateway",
) -> tuple[int, str]:
    if header_priority and str(header_priority).strip():
        return normalize_priority(header_priority, default="normal")
    src = str(source_tag or "").lower()
    if src.startswith("batch:"):
        return PRIORITY_LOW, "low"
    if src == "anthropic":
        return PRIORITY_HIGH, "high"
    mod = str(requested_model or "").strip().lower()
    if mod in ("auto:agent", "auto:agent-smart") or mod.startswith(("claude-", "gpt-5", "o3", "o4", "codex")):
        return PRIORITY_HIGH, "high"
    if mod == "auto:daily-free":
        return PRIORITY_LOW, "low"
    return PRIORITY_NORMAL, "normal"


class SlotLease:
    def __init__(
        self,
        acquired: bool,
        *,
        priority_name: str,
        wait_ms: int = 0,
        retry_after_sec: int = 0,
        reason: str = "",
        release_fn: Callable[[], None] | None = None,
    ) -> None:
        self.acquired = acquired
        self.priority_name = priority_name
        self.wait_ms = wait_ms
        self.retry_after_sec = retry_after_sec
        self.reason = reason
        self._release_fn = release_fn
        self._released = False

    def release(self) -> None:
        if not self._released and self._release_fn is not None:
            self._released = True
            self._release_fn()


class GatewayScheduler:
    """Thread-safe in-memory priority gate, per-channel concurrency & RPM controller, and batch queue."""

    def __init__(
        self,
        *,
        max_global_in_flight: int = 16,
        max_batch_in_flight: int = 4,
        max_queue_depth: int = 64,
        max_concurrent_batch_jobs: int = 2,
        wait_timeout_high: float = 20.0,
        wait_timeout_normal: float = 25.0,
        wait_timeout_low: float = 60.0,
        rpm_safety_ratio: float = 0.9,
    ) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._chan_cond = threading.Condition(self._lock)
        self._seq = itertools.count(1)

        self.max_global_in_flight = max(1, int(max_global_in_flight))
        self.max_batch_in_flight = max(1, min(self.max_global_in_flight, int(max_batch_in_flight)))
        self.max_queue_depth = max(1, int(max_queue_depth))
        self.max_concurrent_batch_jobs = max(1, int(max_concurrent_batch_jobs))
        self.wait_timeout_high = float(wait_timeout_high)
        self.wait_timeout_normal = float(wait_timeout_normal)
        self.wait_timeout_low = float(wait_timeout_low)
        self.rpm_safety_ratio = max(0.5, min(1.0, float(rpm_safety_ratio)))

        # Global admission state
        self._in_flight_by_prio: dict[int, int] = {PRIORITY_HIGH: 0, PRIORITY_NORMAL: 0, PRIORITY_LOW: 0}
        self._wait_heap: list[tuple[int, int]] = []
        self._active_waiters: dict[int, int] = {}  # seq -> priority_int

        # Per-channel concurrency & 60s sliding-window RPM state
        self._chan_in_flight: dict[str, int] = {}
        self._chan_rpm_ts: dict[str, collections.deque[float]] = {}

        # Global batch job queue
        self._running_batch_ids: set[str] = set()
        self._queued_batches: collections.deque[tuple[str, Callable[[], None]]] = collections.deque()

        # Observability counters
        self._total_admitted = 0
        self._total_queued_waits = 0
        self._total_rejected_429 = 0
        self._total_rpm_deferred = 0
        self._total_concurrency_deferred = 0

    def configure(
        self,
        *,
        max_global_in_flight: int | None = None,
        max_batch_in_flight: int | None = None,
        max_queue_depth: int | None = None,
        max_concurrent_batch_jobs: int | None = None,
    ) -> None:
        with self._cond:
            if max_global_in_flight is not None:
                self.max_global_in_flight = max(1, int(max_global_in_flight))
            if max_batch_in_flight is not None:
                self.max_batch_in_flight = max(1, min(self.max_global_in_flight, int(max_batch_in_flight)))
            if max_queue_depth is not None:
                self.max_queue_depth = max(1, int(max_queue_depth))
            if max_concurrent_batch_jobs is not None:
                self.max_concurrent_batch_jobs = max(1, int(max_concurrent_batch_jobs))
            self._cond.notify_all()
            self._pump_batch_queue_locked()

    def reset_for_tests(self) -> None:
        with self._cond:
            self._in_flight_by_prio = {PRIORITY_HIGH: 0, PRIORITY_NORMAL: 0, PRIORITY_LOW: 0}
            self._wait_heap.clear()
            self._active_waiters.clear()
            self._chan_in_flight.clear()
            self._chan_rpm_ts.clear()
            self._running_batch_ids.clear()
            self._queued_batches.clear()
            self._total_admitted = 0
            self._total_queued_waits = 0
            self._total_rejected_429 = 0
            self._total_rpm_deferred = 0
            self._total_concurrency_deferred = 0
            self._cond.notify_all()
            self._chan_cond.notify_all()

    # ── Global Priority Admission Gate ────────────────────────────────────────

    def _total_in_flight_locked(self) -> int:
        return (
            self._in_flight_by_prio[PRIORITY_HIGH]
            + self._in_flight_by_prio[PRIORITY_NORMAL]
            + self._in_flight_by_prio[PRIORITY_LOW]
        )

    def _can_admit_locked(self, prio: int) -> bool:
        if self._total_in_flight_locked() >= self.max_global_in_flight:
            return False
        if prio == PRIORITY_LOW:
            if self._in_flight_by_prio[PRIORITY_LOW] >= self.max_batch_in_flight:
                return False
            # Always yield to any waiting high-priority interactive request
            if any(p == PRIORITY_HIGH for p in self._active_waiters.values()):
                return False
        return True

    def _prune_heap_locked(self) -> None:
        while self._wait_heap and self._wait_heap[0][1] not in self._active_waiters:
            heapq.heappop(self._wait_heap)

    def _is_next_eligible_locked(self, seq: int, prio: int) -> bool:
        """True if no active waiter with strictly higher priority (or earlier seq at same priority) can run first."""
        if not self._can_admit_locked(prio):
            return False
        for w_seq, w_prio in self._active_waiters.items():
            if w_seq == seq:
                continue
            if (w_prio, w_seq) < (prio, seq) and self._can_admit_locked(w_prio):
                return False
        return True

    def acquire_request_slot(
        self,
        priority: str | int = "normal",
        *,
        wait_timeout: float | None = None,
    ) -> SlotLease:
        prio, prio_name = normalize_priority(priority)
        if wait_timeout is None:
            wait_timeout = (
                self.wait_timeout_high
                if prio == PRIORITY_HIGH
                else (self.wait_timeout_low if prio == PRIORITY_LOW else self.wait_timeout_normal)
            )
        t0 = time.monotonic()

        with self._cond:
            # Fast path: no waiters with higher priority and capacity immediately available
            if not self._active_waiters and self._can_admit_locked(prio):
                self._in_flight_by_prio[prio] += 1
                self._total_admitted += 1
                return SlotLease(
                    True,
                    priority_name=prio_name,
                    wait_ms=0,
                    release_fn=lambda: self._release_request_slot(prio),
                )

            # Backpressure guard when queue is full
            if len(self._active_waiters) >= self.max_queue_depth:
                self._total_rejected_429 += 1
                return SlotLease(
                    False,
                    priority_name=prio_name,
                    wait_ms=0,
                    retry_after_sec=3,
                    reason=f"网关当前排队已满（{len(self._active_waiters)}/{self.max_queue_depth}），请稍后重试",
                )

            seq = next(self._seq)
            self._active_waiters[seq] = prio
            heapq.heappush(self._wait_heap, (prio, seq))
            self._total_queued_waits += 1
            deadline = t0 + max(0.05, float(wait_timeout))

            try:
                while True:
                    if self._is_next_eligible_locked(seq, prio):
                        self._active_waiters.pop(seq, None)
                        self._prune_heap_locked()
                        self._in_flight_by_prio[prio] += 1
                        self._total_admitted += 1
                        wait_ms = int((time.monotonic() - t0) * 1000)
                        return SlotLease(
                            True,
                            priority_name=prio_name,
                            wait_ms=wait_ms,
                            release_fn=lambda: self._release_request_slot(prio),
                        )
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        self._active_waiters.pop(seq, None)
                        self._prune_heap_locked()
                        self._total_rejected_429 += 1
                        wait_ms = int((time.monotonic() - t0) * 1000)
                        return SlotLease(
                            False,
                            priority_name=prio_name,
                            wait_ms=wait_ms,
                            retry_after_sec=5,
                            reason=f"网关并发拥挤，排队等待超时（{wait_ms}ms，优先级 {prio_name}）",
                        )
                    self._cond.wait(timeout=min(rem, 0.25))
            except BaseException:
                self._active_waiters.pop(seq, None)
                self._prune_heap_locked()
                self._cond.notify_all()
                raise

    def _release_request_slot(self, prio: int) -> None:
        with self._cond:
            self._in_flight_by_prio[prio] = max(0, self._in_flight_by_prio.get(prio, 0) - 1)
            self._cond.notify_all()

    @contextmanager
    def request_slot(
        self,
        priority: str | int = "normal",
        *,
        wait_timeout: float | None = None,
    ) -> Iterator[SlotLease]:
        lease = self.acquire_request_slot(priority, wait_timeout=wait_timeout)
        try:
            yield lease
        finally:
            lease.release()

    # ── Per-Channel In-Flight Concurrency & Local 60s RPM Sliding Window ─────

    def channel_concurrency_limit(self, acc: dict[str, Any]) -> int:
        raw = acc.get("maxConcurrency")
        if raw is not None:
            try:
                v = int(raw)
                if v > 0:
                    return v
            except Exception:
                pass
        pid = str(acc.get("providerId") or "").strip().lower()
        return PROVIDER_DEFAULT_CONCURRENCY.get(pid, 2)

    def channel_rpm_soft_limit(self, acc: dict[str, Any]) -> int:
        try:
            rpm = int(acc.get("rpmLimit") or 0)
        except Exception:
            rpm = 0
        if rpm <= 0:
            return 0
        return max(1, int(rpm * self.rpm_safety_ratio))

    def _prune_rpm_locked(self, account_id: str, now_m: float) -> collections.deque[float]:
        dq = self._chan_rpm_ts.get(account_id)
        if dq is None:
            dq = collections.deque()
            self._chan_rpm_ts[account_id] = dq
            return dq
        cutoff = now_m - 60.0
        while dq and dq[0] <= cutoff:
            dq.popleft()
        return dq

    def get_channel_load(self, acc: dict[str, Any]) -> dict[str, Any]:
        aid = str(acc.get("id") or "")
        cap = self.channel_concurrency_limit(acc)
        rpm_soft = self.channel_rpm_soft_limit(acc)
        now_m = time.monotonic()
        with self._lock:
            inf = int(self._chan_in_flight.get(aid, 0))
            dq = self._prune_rpm_locked(aid, now_m)
            rpm_used = len(dq)
        conc_sat = inf >= cap
        rpm_sat = rpm_soft > 0 and rpm_used >= rpm_soft
        return {
            "inFlight": inf,
            "maxConcurrency": cap,
            "rpmUsed": rpm_used,
            "rpmSoftLimit": rpm_soft,
            "concurrencySaturated": conc_sat,
            "rpmSaturated": rpm_sat,
            "congested": conc_sat or rpm_sat,
        }

    def try_acquire_channel(self, acc: dict[str, Any], *, force: bool = False) -> tuple[bool, str]:
        """Try to acquire an in-flight + local RPM slot for `acc` without blocking."""
        aid = str(acc.get("id") or "")
        cap = self.channel_concurrency_limit(acc)
        rpm_soft = self.channel_rpm_soft_limit(acc)
        now_m = time.monotonic()
        with self._lock:
            inf = int(self._chan_in_flight.get(aid, 0))
            dq = self._prune_rpm_locked(aid, now_m)
            if not force:
                if inf >= cap:
                    self._total_concurrency_deferred += 1
                    return False, "channel_concurrency_cap"
                if rpm_soft > 0 and len(dq) >= rpm_soft:
                    self._total_rpm_deferred += 1
                    return False, "channel_rpm_cap"
            self._chan_in_flight[aid] = inf + 1
            dq.append(now_m)
            return True, "ok"

    def wait_for_any_channel(
        self,
        candidates: list[tuple[dict[str, Any], str, bool]],
        *,
        timeout: float = 3.0,
    ) -> tuple[int, dict[str, Any], str, bool] | None:
        """Wait briefly for ANY candidate in `candidates` to have free concurrency & RPM headroom."""
        if not candidates:
            return None
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self._chan_cond:
            while True:
                now_m = time.monotonic()
                for idx, (acc, mod, is_paid) in enumerate(candidates):
                    aid = str(acc.get("id") or "")
                    cap = self.channel_concurrency_limit(acc)
                    rpm_soft = self.channel_rpm_soft_limit(acc)
                    inf = int(self._chan_in_flight.get(aid, 0))
                    dq = self._prune_rpm_locked(aid, now_m)
                    if inf < cap and (rpm_soft <= 0 or len(dq) < rpm_soft):
                        self._chan_in_flight[aid] = inf + 1
                        dq.append(now_m)
                        return idx, acc, mod, is_paid
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self._chan_cond.wait(timeout=min(rem, 0.25))

    def release_channel(self, account_id: str) -> None:
        aid = str(account_id or "")
        if not aid:
            return
        with self._chan_cond:
            cur = int(self._chan_in_flight.get(aid, 0))
            if cur <= 1:
                self._chan_in_flight.pop(aid, None)
            else:
                self._chan_in_flight[aid] = cur - 1
            self._chan_cond.notify_all()

    # ── Global Bounded Batch Job Queue ────────────────────────────────────────

    def enqueue_batch_job(self, job_id: str, start_fn: Callable[[], None]) -> tuple[bool, int]:
        """Start `job_id` immediately if capacity exists, otherwise queue it cleanly.
        Returns `(started_immediately, queue_position)` where `queue_position == 0` when running.
        """
        with self._lock:
            if len(self._running_batch_ids) < self.max_concurrent_batch_jobs:
                self._running_batch_ids.add(job_id)
                started = True
                qpos = 0
            else:
                self._queued_batches.append((job_id, start_fn))
                started = False
                qpos = len(self._queued_batches)
        if started:
            start_fn()
        return started, qpos

    def cancel_queued_batch_job(self, job_id: str) -> bool:
        with self._lock:
            kept: collections.deque[tuple[str, Callable[[], None]]] = collections.deque()
            removed = False
            while self._queued_batches:
                jid, fn = self._queued_batches.popleft()
                if jid == job_id:
                    removed = True
                else:
                    kept.append((jid, fn))
            self._queued_batches = kept
            return removed

    def finish_batch_job(self, job_id: str) -> None:
        to_start: list[Callable[[], None]] = []
        with self._lock:
            self._running_batch_ids.discard(job_id)
            while self._queued_batches and len(self._running_batch_ids) < self.max_concurrent_batch_jobs:
                next_jid, next_fn = self._queued_batches.popleft()
                self._running_batch_ids.add(next_jid)
                to_start.append(next_fn)
        for fn in to_start:
            fn()

    def _pump_batch_queue_locked(self) -> None:
        to_start: list[Callable[[], None]] = []
        while self._queued_batches and len(self._running_batch_ids) < self.max_concurrent_batch_jobs:
            next_jid, next_fn = self._queued_batches.popleft()
            self._running_batch_ids.add(next_jid)
            to_start.append(next_fn)
        for fn in to_start:
            threading.Thread(target=fn, daemon=True, name="tokenspring-batch-promote").start()

    # ── Live Telemetry Snapshot ───────────────────────────────────────────────

    def get_snapshot(self) -> dict[str, Any]:
        now_m = time.monotonic()
        with self._lock:
            q_counts = {PRIORITY_HIGH: 0, PRIORITY_NORMAL: 0, PRIORITY_LOW: 0}
            for p in self._active_waiters.values():
                q_counts[p] = q_counts.get(p, 0) + 1
            active_chans: dict[str, dict[str, int]] = {}
            all_aids = set(self._chan_in_flight.keys()) | set(self._chan_rpm_ts.keys())
            for aid in all_aids:
                inf = int(self._chan_in_flight.get(aid, 0))
                rpm = len(self._prune_rpm_locked(aid, now_m))
                if inf > 0 or rpm > 0:
                    active_chans[aid] = {"inFlight": inf, "rpmLast60s": rpm}
            return {
                "maxGlobalInFlight": self.max_global_in_flight,
                "maxBatchInFlight": self.max_batch_in_flight,
                "maxQueueDepth": self.max_queue_depth,
                "maxConcurrentBatchJobs": self.max_concurrent_batch_jobs,
                "inFlight": self._total_in_flight_locked(),
                "inFlightByPriority": {
                    "high": self._in_flight_by_prio[PRIORITY_HIGH],
                    "normal": self._in_flight_by_prio[PRIORITY_NORMAL],
                    "low": self._in_flight_by_prio[PRIORITY_LOW],
                },
                "queued": len(self._active_waiters),
                "queuedByPriority": {
                    "high": q_counts[PRIORITY_HIGH],
                    "normal": q_counts[PRIORITY_NORMAL],
                    "low": q_counts[PRIORITY_LOW],
                },
                "runningBatchJobs": len(self._running_batch_ids),
                "queuedBatchJobs": len(self._queued_batches),
                "totalAdmitted": self._total_admitted,
                "totalQueuedWaits": self._total_queued_waits,
                "totalRejected429": self._total_rejected_429,
                "totalRpmDeferred": self._total_rpm_deferred,
                "totalConcurrencyDeferred": self._total_concurrency_deferred,
                "activeChannels": active_chans,
            }


# Process-wide singleton used by gateway_engine, serve.py, and CLI diagnostics
SCHEDULER = GatewayScheduler()

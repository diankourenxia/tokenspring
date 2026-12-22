#!/usr/bin/env python3
"""
TokenSpring (算力泉) — Global CLI (`tokenspring`)
=================================================
Quick command-line access to the local TokenSpring free LLM pool from any
terminal, shell pipeline, or project directory.

Subcommands:
  tokenspring status               Show live gateway health, pool channels & today's usage
  tokenspring ask [PROMPT...]      Ask a question (supports stdin pipe, -m, -s, --stream, --json)
  tokenspring batch [OPTIONS]      Run parallel batch prompts from a file or stdin
  tokenspring review [OPTIONS]     Show today's (or --date) quota utilization review
  tokenspring models               List available virtual routes & live models
  tokenspring llms                 Print machine-readable /llms.txt manifest
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SDK_DIR = ROOT / "sdk"
for p in (str(SDK_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import tokenspring  # noqa: E402


def _cmd_status(client: tokenspring.TokenSpringClient, args: argparse.Namespace) -> int:
    h = client.health(timeout=4.0)
    m = client.manifest(timeout=6.0)
    if args.json:
        print(json.dumps({"health": h, "manifest": m}, ensure_ascii=False, indent=2))
        return 0
    s = h.get("summary") or {}
    sc = h.get("scheduler") or {}
    print(f"TokenSpring · 算力泉  ({client.base_url})")
    print(
        f"状态: {'在线' if h.get('ok') else '离线'}  |  健康通道: {s.get('healthyAccounts', 0)}/{s.get('inPoolAccounts', 0)}  |  "
        f"今日调用: {s.get('callsToday', 0)}/{s.get('dailyCapacity', 0)}  |  Token: {s.get('tokensToday', 0):,}"
    )
    if sc:
        print(
            f"调度: 并发 {sc.get('inFlight', 0)}/{sc.get('maxGlobalInFlight', 16)}  |  "
            f"排队 {sc.get('queued', 0)}/{sc.get('maxQueueDepth', 64)}  |  "
            f"批量任务 {sc.get('runningBatchJobs', 0)}运行/{sc.get('queuedBatchJobs', 0)}排队"
        )
    avail = m.get("availableChannels") or []
    if avail:
        print("\n可用免费通道:")
        for c in avail:
            print(
                f"  - {c.get('providerId'):<22} {c.get('defaultModel'):<36} "
                f"{str(c.get('latencyMs') or 0):>5}ms  {c.get('balanceHeadline')}"
            )
    return 0


def _read_prompt(args: argparse.Namespace) -> str:
    arg_text = " ".join(args.prompt or []).strip()
    stdin_text = ""
    if not sys.stdin.isatty():
        stdin_text = sys.stdin.read().strip()
    if arg_text and stdin_text:
        return f"{arg_text}\n\n{stdin_text}"
    return arg_text or stdin_text


def _cmd_ask(client: tokenspring.TokenSpringClient, args: argparse.Namespace) -> int:
    prompt = _read_prompt(args)
    if not prompt:
        print("用法: tokenspring ask [-m auto:free] [-s SYSTEM] [--stream|--json] \"你的问题\"", file=sys.stderr)
        return 2

    if args.stream and not args.json:
        prov = ""
        mod = ""
        bill = ""
        got_content = False
        reasoning_buf: list[str] = []
        for chunk in client.stream(
            prompt,
            model=args.model,
            system=args.system or None,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            priority=args.priority or None,
            timeout=args.timeout,
        ):
            if chunk.get("provider"):
                prov = chunk["provider"]
            if chunk.get("model"):
                mod = chunk["model"]
            if chunk.get("billing"):
                bill = chunk["billing"]
            delta = chunk.get("delta") or ""
            if delta:
                got_content = True
                sys.stdout.write(delta)
                sys.stdout.flush()
            elif chunk.get("reasoning"):
                reasoning_buf.append(str(chunk["reasoning"]))
        if not got_content and reasoning_buf:
            sys.stdout.write("".join(reasoning_buf))
            sys.stdout.flush()
        sys.stdout.write("\n")
        if args.meta:
            print(f"[route: {prov or '?'} / {mod or args.model} · {bill or 'free'}]", file=sys.stderr)
        return 0

    if args.json:
        res = client.chat_json(
            prompt,
            model=args.model,
            system=args.system or None,
            temperature=args.temperature if args.temperature is not None else 0.1,
            max_tokens=args.max_tokens,
            priority=args.priority or None,
            timeout=args.timeout,
        )
        print(json.dumps(res["data"], ensure_ascii=False, indent=2))
        if args.meta:
            tok = ((res.get("usage") or {}).get("total_tokens")) or 0
            print(f"[route: {res.get('provider')} / {res.get('model')} · {res.get('billing')} · {tok} tok]", file=sys.stderr)
        return 0

    res = client.chat(
        prompt,
        model=args.model,
        system=args.system or None,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        priority=args.priority or None,
        timeout=args.timeout,
    )
    print(res["text"])
    if args.meta:
        tok = ((res.get("usage") or {}).get("total_tokens")) or 0
        print(f"[route: {res.get('provider')} / {res.get('model')} · {res.get('billing')} · {tok} tok]", file=sys.stderr)
    return 0


def _cmd_batch(client: tokenspring.TokenSpringClient, args: argparse.Namespace) -> int:
    if args.file:
        raw = Path(args.file).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()
    else:
        print("请通过 -f FILE 或标准输入提供每行一条的批量输入。", file=sys.stderr)
        return 2

    items = [line.strip() for line in raw.splitlines() if line.strip()]
    if not items:
        print("未读取到有效输入行。", file=sys.stderr)
        return 2

    def _prog(job: dict) -> None:
        if not args.quiet:
            st = job.get("status")
            if st == "queued":
                msg = f"\r[batch {job.get('id')}] 排队中 (第 {job.get('queuePosition', 1)} 位)..."
            else:
                msg = (
                    f"\r[batch {job.get('id')}] {job.get('completed', 0)}/{job.get('total', len(items))} "
                    f"(ok={job.get('succeeded', 0)}, fail={job.get('failed', 0)})"
                )
            print(msg, end="", file=sys.stderr, flush=True)

    job = client.batch(
        items,
        prompt_template=args.template,
        model=args.model,
        system=args.system or None,
        name=args.name,
        concurrency=args.concurrency,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        on_progress=_prog,
    )
    if not args.quiet:
        print("", file=sys.stderr)

    rows = job.get("rows") or []
    if args.json:
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
    else:
        for r in rows:
            status = r.get("status")
            idx = r.get("idx")
            if status == "ok":
                print(f"[{idx}] ({r.get('actualModel')}) {r.get('output')}")
            else:
                print(f"[{idx}] ERROR: {r.get('error')}")
    return 0 if int(job.get("failed") or 0) == 0 else 1


def _cmd_review(client: tokenspring.TokenSpringClient, args: argparse.Namespace) -> int:
    if args.list:
        res = client.list_reviews(limit=args.limit)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        for item in res.get("reviews") or []:
            print(f"{item['date']}  {item['bytes']:>6}B  {item['updatedAt']}  {item['path']}")
        return 0

    fmt = "json" if args.json else "md"
    try:
        out = client.daily_review(date=args.date or None, fmt=fmt, save=args.save)
    except tokenspring.TokenSpringError:
        import daily_review  # local fallback when gateway is offline

        res = daily_review.generate_daily_review(args.date or None, save=args.save, in_process=False)
        out = res if args.json else res["markdown"]

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(str(out).rstrip())
    return 0


def _cmd_models(client: tokenspring.TokenSpringClient, args: argparse.Namespace) -> int:
    res = client.models()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    for item in res.get("data") or []:
        mid = item.get("id") or ""
        owner = item.get("owned_by") or ""
        print(f"{mid:<48}  {owner}")
    return 0


def _cmd_llms(client: tokenspring.TokenSpringClient, _args: argparse.Namespace) -> int:
    print(client.llms_txt().rstrip())
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="tokenspring",
        description="TokenSpring (算力泉) — Local free LLM pool CLI",
    )
    ap.add_argument("--url", default=None, help="Gateway URL (default: $TOKENSPRING_URL or http://127.0.0.1:8789)")
    ap.add_argument("--api-key", default=None, help="Gateway API Key (default: $TOKENSPRING_API_KEY)")

    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Show live gateway status and available channels")
    p_st.add_argument("--json", action="store_true", help="Output raw JSON")
    p_st.set_defaults(func=_cmd_status)

    p_ask = sub.add_parser("ask", help="Send a prompt to TokenSpring (reads stdin if piped)")
    p_ask.add_argument("-m", "--model", default="auto:free", help="Route or model (default: auto:free)")
    p_ask.add_argument("-s", "--system", default="", help="Optional system prompt")
    p_ask.add_argument("--stream", action="store_true", help="Stream tokens as they arrive")
    p_ask.add_argument("--json", action="store_true", help="Enforce and pretty-print JSON output")
    p_ask.add_argument("--temperature", type=float, default=None, help="Sampling temperature")
    p_ask.add_argument("--max-tokens", type=int, default=None, help="Max output tokens")
    p_ask.add_argument("--priority", choices=("high", "normal", "low"), default="", help="Scheduler priority (high/normal/low)")
    p_ask.add_argument("--timeout", type=float, default=90.0, help="Request timeout in seconds")
    p_ask.add_argument("--meta", action="store_true", help="Print routed provider/model/tokens to stderr")
    p_ask.add_argument("prompt", nargs="*", help="Prompt text (or pipe via stdin)")
    p_ask.set_defaults(func=_cmd_ask)

    p_bat = sub.add_parser("batch", help="Run a parallel batch job over lines from a file or stdin")
    p_bat.add_argument("-f", "--file", default="", help="Input file (one item per line; default: stdin)")
    p_bat.add_argument("-m", "--model", default="auto:free", help="Route or model (default: auto:free)")
    p_bat.add_argument("-t", "--template", default="{{input}}", help="Prompt template with {{input}}")
    p_bat.add_argument("-s", "--system", default="", help="Optional system prompt")
    p_bat.add_argument("-c", "--concurrency", type=int, default=3, help="Worker concurrency (1-8)")
    p_bat.add_argument("--max-tokens", type=int, default=800, help="Max tokens per item")
    p_bat.add_argument("--temperature", type=float, default=0.4, help="Sampling temperature")
    p_bat.add_argument("--name", default="cli-batch", help="Batch job display name")
    p_bat.add_argument("--json", action="store_true", help="Output JSONL rows")
    p_bat.add_argument("-q", "--quiet", action="store_true", help="Hide stderr progress updates")
    p_bat.set_defaults(func=_cmd_batch)

    p_rev = sub.add_parser("review", help="Show or save daily quota utilization review")
    p_rev.add_argument("--date", default="", help="Target date YYYY-MM-DD (default: today Asia/Shanghai)")
    p_rev.add_argument("--save", action="store_true", help="Persist report to data/daily-reviews/")
    p_rev.add_argument("--json", action="store_true", help="Output structured JSON")
    p_rev.add_argument("--list", action="store_true", help="List saved daily review reports")
    p_rev.add_argument("--limit", type=int, default=30, help="Max items for --list")
    p_rev.set_defaults(func=_cmd_review)

    p_mod = sub.add_parser("models", help="List virtual routes and available models")
    p_mod.add_argument("--json", action="store_true", help="Output raw JSON")
    p_mod.set_defaults(func=_cmd_models)

    p_llms = sub.add_parser("llms", help="Print /llms.txt machine-readable manifest")
    p_llms.set_defaults(func=_cmd_llms)

    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    client = tokenspring.TokenSpringClient(base_url=args.url, api_key=args.api_key)
    try:
        return int(args.func(client, args))
    except tokenspring.TokenSpringError as exc:
        print(f"[tokenspring] {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

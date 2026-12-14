from __future__ import annotations

import argparse
import http.client
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

import evaluation


def request(port: int, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: int = 900) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    payload = json.dumps(body).encode() if body is not None else None
    conn.request(method, path, payload, {"Content-Type": "application/json"})
    return conn.getresponse()


def run_one(port: int, provider: str, model: str, item: Dict[str, Any], run: int, options: Dict[str, Any]) -> Dict[str, Any]:
    started = time.perf_counter()
    record: Dict[str, Any] = {"model": model, "item": item["id"], "run": run, "answer": "", "status": "error", "metrics": {}}
    first, thinking, done = None, 0, False
    body = {"provider": provider, "model": model, "messages": [{"role": "user", "content": item["prompt"]}],
            "temperature": options["temperature"], "num_predict": options["limit"], "seed": 1000 + run}
    if options.get("think") is not None:
        body["think"] = options["think"]
    try:
        response = request(port, "POST", "/api/chat", body)
        if response.status != 200:
            record["error"] = json.loads(response.read() or b"{}").get("error", f"HTTP {response.status}")
            return record
        for raw in response:
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            event = json.loads(line)
            if event["type"] == "error":
                record["error"] = event["message"]
                break
            if event["type"] in {"delta", "thinking"} and first is None:
                first = (time.perf_counter() - started) * 1000
            if event["type"] == "thinking":
                thinking += len(event["text"])
            elif event["type"] == "delta":
                record["answer"] += event["text"]
            elif event["type"] == "done":
                done = True
                record["reason"] = event.get("reason")
                record["metrics"].update(event.get("stats") or {})
                record["metrics"]["tokens"] = event.get("tokens")
        record["status"] = "complete" if done else "error"
    except (OSError, ValueError) as exc:
        record["error"] = str(exc)
    record["metrics"].update({"ttftMs": None if first is None else round(first), "totalMs": round((time.perf_counter() - started) * 1000), "thinkingChars": thinking})
    return record


def markdown_summary(report: Dict[str, Any], args: argparse.Namespace) -> str:
    def cell(rate: Dict[str, Any]) -> str:
        if not rate["n"]:
            return "–"
        low, high = rate["ci95"]
        return f"{rate['value'] * 100:.0f}% ({low * 100:.0f}–{high * 100:.0f}%), {rate['k']}/{rate['n']}"
    models = list(report["models"])
    lines = [f"# Evaluation `{report['suite']}`", "", f"Settings: temperature {args.temperature}, token limit {args.limit}, think={args.think}, repeats {args.repeats}, mode {args.mode}.", "",
             "| Metric | " + " | ".join(models) + " |", "|---|" + "---|" * len(models)]
    rows = [("Accuracy", lambda m: cell(m["accuracy"])), ("Hallucination rate", lambda m: cell(m["hallucination"])),
            ("Wrong share of answers given", lambda m: cell(m["errorRateWhenAnswering"])), ("Over-abstention", lambda m: cell(m["overAbstention"])),
            ("Median TTFT [s]", lambda m: "–" if m["medianTtftMs"] is None else f"{m['medianTtftMs'] / 1000:.2f}"),
            ("Median speed [tok/s]", lambda m: "–" if m["medianTokensPerSecond"] is None else f"{m['medianTokensPerSecond']:.1f}"),
            ("Median time per task [s]", lambda m: "–" if m["medianTotalMs"] is None else f"{m['medianTotalMs'] / 1000:.1f}"),
            ("Empty answers", lambda m: str(m["emptyAnswers"])), ("Verdicts to review", lambda m: str(m["reviewCount"]))]
    for title, fn in rows:
        lines.append(f"| {title} | " + " | ".join(fn(report["models"][m]) for m in models) + " |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--provider", default="ollama", choices=["ollama", "groq"])
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--suite", default="pl_basic")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--limit", type=int, default=2048, help="token limit per answer (num_predict)")
    parser.add_argument("--think", default="default", choices=["default", "off", "low", "medium", "high"])
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--mode", default="parallel", choices=["parallel", "sequential"], help="parallel = all models answer each task at the same time")
    parser.add_argument("--only", nargs="*", help="run only these item ids or categories")
    parser.add_argument("--out", default="results")
    parser.add_argument("--name", default=None)
    args = parser.parse_args()

    suite = evaluation.load_suite(args.suite)
    public = {i["id"]: i for i in evaluation.public_suite(suite)["items"]}
    items = [public[i["id"]] for i in suite["items"] if not args.only or i["id"] in args.only or i["category"] in args.only]
    think = {"default": None, "off": False}.get(args.think, args.think)
    options = {"temperature": args.temperature, "limit": args.limit, "think": think}
    records: List[Dict[str, Any]] = []
    started = time.time()
    total = len(items) * args.repeats
    done = 0

    def task(model: str, item: Dict[str, Any], run: int) -> Dict[str, Any]:
        return run_one(args.port, args.provider, model, item, run, options)

    try:
        if args.mode == "parallel":
            with ThreadPoolExecutor(max_workers=min(3, len(args.models))) as pool:
                for run in range(args.repeats):
                    for item in items:
                        records.extend(pool.map(lambda m, item=item, run=run: task(m, item, run), args.models))
                        done += 1
                        print(f"\r{done}/{total} tasks, {time.time() - started:.0f} s", end="", file=sys.stderr, flush=True)
        else:
            for model in args.models:
                for run in range(args.repeats):
                    for item in items:
                        records.append(task(model, item, run))
                        print(f"\r{model}: {len(records)} answers, {time.time() - started:.0f} s", end="", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("\nInterrupted; reporting what was collected.", file=sys.stderr)
    print(file=sys.stderr)
    errors = [r for r in records if r["status"] != "complete"]
    if errors:
        print(f"{len(errors)} answers failed; first error: {errors[0].get('error')}", file=sys.stderr)
    report = evaluation.build_report(suite, records)
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    name = args.name or time.strftime("%Y%m%d-%H%M%S")
    payload = {"app": "Parallel", "suite": args.suite, "exportedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "settings": {"temperature": args.temperature, "limit": args.limit, "think": args.think, "repeats": args.repeats, "mode": args.mode, "models": args.models},
               "wallSeconds": round(time.time() - started, 1), "records": records, "overrides": {}, "report": report}
    (out / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"{name}.csv").write_text(evaluation.report_csv(report), encoding="utf-8")
    (out / f"{name}.md").write_text(markdown_summary(report, args), encoding="utf-8")
    print(markdown_summary(report, args))
    print(f"Saved {out / (name + '.json')} (open it in the Evaluate view with “Open results file”).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

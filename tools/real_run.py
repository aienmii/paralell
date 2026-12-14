#!/usr/bin/env python3
"""Measurement run with real Ollama models (the experiments of the thesis, chapter on real models).

Run it from your IDE (green Run button) or:  python3 tools/real_run.py [--models a b c]
It needs Ollama running. If Parallel is not already listening on --port, it starts the server itself.
Everything is written to results/real/ (system.json, ollama_show.json, concurrency.json, eval_*.json, run.log).
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import bench  # noqa: E402
import evaluation  # noqa: E402
import server  # noqa: E402

OUT = ROOT / "results" / "real"
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "run.log"


def log(message: str) -> None:
    line = time.strftime("%H:%M:%S ") + message
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def save(name: str, data) -> None:
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def ollama(method: str, path: str, body=None, timeout: int = 30):
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
    conn.request(method, path, json.dumps(body).encode() if body is not None else None, {"Content-Type": "application/json"})
    response = conn.getresponse()
    data = json.loads(response.read() or b"{}")
    conn.close()
    return data


def sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def system_info(models):
    info = {"python": sys.version, "platform": platform.platform(), "machine": platform.machine(),
            "cpu": sysctl("machdep.cpu.brand_string"), "ramBytes": int(sysctl("hw.memsize") or 0),
            "cores": os.cpu_count(), "ollamaVersion": ollama("GET", "/api/version").get("version"),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    shown = {}
    for model in models:
        data = ollama("POST", "/api/show", {"model": model})
        shown[model] = {"details": data.get("details"), "capabilities": data.get("capabilities"),
                        "modelInfo": {k: v for k, v in (data.get("model_info") or {}).items() if k.endswith((".context_length", ".block_count", ".embedding_length", ".attention.head_count", ".attention.head_count_kv", "parameter_count", "architecture"))},
                        "parameters": data.get("parameters")}
    save("ollama_show.json", shown)
    return info


def loaded():
    try:
        return [{"name": m.get("name"), "size": m.get("size"), "sizeVram": m.get("size_vram"), "context": m.get("context_length")} for m in ollama("GET", "/api/ps").get("models", [])]
    except (OSError, ValueError):
        return []


def one(port, model, prompt, limit=200):
    item = {"id": "probe", "prompt": prompt}
    return bench.run_one(port, "ollama", model, item, 0, {"temperature": 0.0, "limit": limit, "think": False})


def concurrency(port, models, repeats=3):
    prompt = "Wyjaśnij w trzech zdaniach, czym jest protokół TCP."
    log("R2: warming each model (loads it into memory)")
    warm = {}
    for model in models:
        started = time.time()
        record = one(port, model, "Powiedz „gotowe”.", 20)
        warm[model] = {"seconds": round(time.time() - started, 1), "status": record["status"], "loadMs": record["metrics"].get("loadMs"), "error": record.get("error")}
        log(f"  warm {model}: {warm[model]}")
    runs = []
    for rep in range(repeats):
        started = time.perf_counter()
        sequential = [one(port, m, prompt) for m in models]
        m_seq = time.perf_counter() - started
        ps_before = loaded()
        results = {}
        started = time.perf_counter()
        threads = [threading.Thread(target=lambda m=m, results=results: results.__setitem__(m, one(port, m, prompt))) for m in models]
        for t in threads:
            t.start()
        samples = []
        while any(t.is_alive() for t in threads):
            time.sleep(1.0)
            samples.append(loaded())
        for t in threads:
            t.join()
        m_par = time.perf_counter() - started
        runs.append({"rep": rep, "makespanSequentialS": round(m_seq, 2), "makespanParallelS": round(m_par, 2), "speedup": round(m_seq / m_par, 3),
                     "sequential": [{k: r.get(k) for k in ("model", "status", "error")} | r["metrics"] for r in sequential],
                     "parallel": [{k: r.get(k) for k in ("model", "status", "error")} | r["metrics"] for r in results.values()],
                     "loadedBefore": ps_before, "loadedDuring": samples[-1] if samples else []})
        log(f"  rep {rep}: M_seq={m_seq:.1f}s M_par={m_par:.1f}s speedup={m_seq / m_par:.2f}; loaded={[m['name'] for m in (samples[-1] if samples else [])]}")
    out = {"prompt": prompt, "warm": warm, "runs": runs}
    save("concurrency.json", out)
    return out


def evaluate(port, models, name, mode, think, repeats=1, only=None, temperature=0.0, limit=3000):
    suite = evaluation.load_suite("pl_basic")
    public = {i["id"]: i for i in evaluation.public_suite(suite)["items"]}
    items = [public[i["id"]] for i in suite["items"] if not only or i["category"] in only]
    options = {"temperature": temperature, "limit": limit, "think": think}
    records = []
    started = time.time()
    log(f"EVAL {name}: {len(items)} items x {repeats} runs, models={models}, mode={mode}, think={think}, T={temperature}")
    jobs = [(run, item) for run in range(repeats) for item in items]
    if mode == "parallel":
        for n, (run, item) in enumerate(jobs, 1):
            batch = {}
            threads = [threading.Thread(target=lambda m=m, batch=batch, item=item, run=run: batch.__setitem__(m, bench.run_one(port, "ollama", m, item, run, options))) for m in models]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            records.extend(batch[m] for m in models)
            if n % 5 == 0:
                log(f"  {n}/{len(jobs)} tasks, {time.time() - started:.0f}s")
    else:
        for model in models:
            for n, (run, item) in enumerate(jobs, 1):
                records.append(bench.run_one(port, "ollama", model, item, run, options))
                if n % 10 == 0:
                    log(f"  {model}: {n}/{len(jobs)}, {time.time() - started:.0f}s")
    report = evaluation.build_report(suite, records)
    errors = [r for r in records if r["status"] != "complete"]
    payload = {"app": "Parallel", "suite": "pl_basic", "settings": {"temperature": temperature, "limit": limit, "think": think, "repeats": repeats, "mode": mode, "models": models, "only": only},
               "wallSeconds": round(time.time() - started, 1), "errors": len(errors), "firstError": errors[0].get("error") if errors else None,
               "records": records, "overrides": {}, "report": report}
    save(f"eval_{name}.json", payload)
    log(f"EVAL {name} done in {payload['wallSeconds']}s, {len(errors)} errors. accuracy: " + ", ".join(f"{m}={d['accuracy']['k']}/{d['accuracy']['n']}" for m, d in report["models"].items()) + "; hallucination: " + ", ".join(f"{m}={d['hallucination']['k']}/{d['hallucination']['n']}" for m, d in report["models"].items()))
    return payload


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--keep", action="store_true", help="keep the server running after the run (for browser testing)")
    parser.add_argument("--models", nargs="*")
    parser.add_argument("--skip", nargs="*", default=[], choices=["concurrency", "eval", "repeat"])
    args = parser.parse_args()
    log("=== real-model run started ===")
    installed = [m["name"] for m in ollama("GET", "/api/tags").get("models", [])]
    models = args.models or installed[:3]
    log(f"installed: {installed}; testing: {models}")
    started_here = None
    try:
        http.client.HTTPConnection("127.0.0.1", args.port, timeout=2).request("GET", "/", headers={"Host": f"localhost:{args.port}"})
    except OSError:
        started_here = server.AppServer(("127.0.0.1", args.port))
        threading.Thread(target=started_here.serve_forever, daemon=True).start()
        log(f"started Parallel on port {args.port}")
    save("system.json", system_info(models))
    log("system info saved")
    if "concurrency" not in args.skip:
        concurrency(args.port, models)
    if "eval" not in args.skip:
        evaluate(args.port, models, "sequential_think_off", "sequential", False)
    if "repeat" not in args.skip:
        evaluate(args.port, models, "repeat_t07", "sequential", False, repeats=3, only=["fakty", "halucynacje"], temperature=0.7)
    log("=== finished ===")
    if started_here and args.keep:
        log(f"server stays up on port {args.port}; stop the run in PyCharm to end it")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    if started_here:
        started_here.shutdown()


if __name__ == "__main__":
    main()

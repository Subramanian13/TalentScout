"""Slice 6 baseline / after workload: real uvicorn + real LangGraph agent + real MCP subprocess(es).

Deterministic agent (no model provider), real MiniLM + retrieval index. The identical workload is
run for the baseline (pre-optimisation) and after (resource reuse) measurements:

    python scripts/benchmarks/slice6_workload.py --label baseline
    python scripts/benchmarks/slice6_workload.py --label after

Two phases per run on one server process: COLD (fresh process, first batch) and WARM (second
identical batch). Queue wait / active duration / completion come from server-side timestamps.
"""
import argparse
import json
import resource
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.benchmarks.bench_common import (
    TreeSampler,
    describe,
    hardware,
    parse_ts,
    peak_concurrency,
    read_events,
    summarize_events,
)
from scripts.slice5_common import ALICE, Server

# B002/B005 stop at clarification (no search/assessment), so the workload uses the briefs that run
# the full search -> assess -> propose path with the deterministic agent.
WORKLOAD_BRIEFS = ("B001", "B003", "B004")
BRIEFS = [b for b in json.loads((ROOT / "data/briefs.json").read_text()) if b["id"] in WORKLOAD_BRIEFS]


def submit_batch(base: str, count: int) -> list[dict]:
    def one(i):
        brief = BRIEFS[i % len(BRIEFS)]
        s = httpx.post(base + "/api/v1/sessions", json={"brief_text": brief["text"]},
                       headers={**ALICE, "Idempotency-Key": f"b-{time.time_ns()}-{i}"}, timeout=60).json()
        t1 = time.time()
        r = httpx.post(base + f"/api/v1/sessions/{s['id']}/executions", json={},
                       headers={**ALICE, "Idempotency-Key": f"e-{time.time_ns()}-{i}"}, timeout=60)
        return {"session": s["id"], "brief": brief["id"], "submitted_at": t1,
                "admit_status": r.status_code, "admit_latency_s": time.time() - t1,
                "execution_id": r.json().get("id")}
    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(one, range(count)))


def collect(base: str, items: list[dict], timeout: float = 900) -> list[dict]:
    deadline = time.monotonic() + timeout
    done = []
    for item in items:
        while True:
            s = httpx.get(base + f"/api/v1/sessions/{item['session']}", headers=ALICE, timeout=30).json()
            if s["state"] in {"AWAITING_SHORTLIST_APPROVAL", "FAILED", "AWAITING_CLARIFICATION"}:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(item["session"])
            time.sleep(0.25)
        ex = httpx.get(base + f"/api/v1/sessions/{item['session']}/executions/{item['execution_id']}",
                       headers=ALICE, timeout=30).json()
        qualified = None
        if s.get("active_proposal_id"):
            proposal = httpx.get(base + f"/api/v1/sessions/{item['session']}/proposals/"
                                 f"{s['active_proposal_id']}", headers=ALICE, timeout=30).json()
            qualified = [c["profile_id"] for c in proposal["candidates"] if c["category"] == "QUALIFIED"]
        done.append({**item, "final_state": s["state"], "qualified": qualified, "created": parse_ts(ex["created_at"]),
                     "started": parse_ts(ex["started_at"]), "finished": parse_ts(ex["finished_at"])})
    return done


def phase_stats(rows: list[dict], wall: float) -> dict:
    ok = [r for r in rows if r["final_state"] == "AWAITING_SHORTLIST_APPROVAL" and r["finished"]]
    queue = [r["started"] - r["created"] for r in ok]
    active = [r["finished"] - r["started"] for r in ok]
    e2e = [r["finished"] - r["created"] for r in ok]
    return {"sessions_submitted": len(rows), "sessions_completed": len(ok),
            "failed": len(rows) - len(ok),
            "final_states": {st: sum(r["final_state"] == st for r in rows)
                             for st in sorted({r["final_state"] for r in rows})}, "wall_seconds": round(wall, 2),
            "throughput_jobs_per_minute": round(len(ok) / wall * 60, 2) if wall else None,
            "queue_wait_s": describe(queue), "active_execution_s": describe(active),
            "end_to_end_completion_s": describe(e2e),
            "admission_latency_s": describe([r["admit_latency_s"] for r in rows]),
            "peak_active_workers": peak_concurrency([(r["started"], r["finished"]) for r in ok]),
            "peak_queue_depth": peak_concurrency([(r["created"], r["started"]) for r in ok])}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--sessions", type=int, default=12, help="sessions per phase")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--max-pending", type=int, default=32)
    ap.add_argument("--no-reuse", action="store_true",
                    help="Slice 5 per-job lifecycle (TALENTSCOUT_REUSE_RESOURCES=false) on current code")
    ap.add_argument("--cold-caches", action="store_true",
                    help="empty agent assessment + embedding caches for this run (first use of every brief is cold)")
    ap.add_argument("--out", default=str(ROOT / "outputs/slice6"))
    args = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix=f"ts6-{args.label}-"))
    metrics = work / "events.jsonl"
    server = Server(work / "bench.db", work / "server.log")
    t0 = time.time()
    cache_env = ({"assessment_cache_dir": work / "cold_assessment_cache",
                  "embedding_cache_dir": work / "cold_embedding_cache"} if args.cold_caches else {})
    server.start(**cache_env, reuse_resources=str(not args.no_reuse).lower(), worker_count=args.workers, max_pending_jobs=args.max_pending, metrics_file=metrics,
                 job_lease_seconds=20, default_deadline_seconds=600)
    startup = time.time() - t0
    sampler = TreeSampler(server.proc.pid).start()
    idle_rss_after_start = sampler.sample()
    result = {"label": args.label, "hardware": hardware(), "cold_caches": args.cold_caches,
              "config": {"worker_count": args.workers, "max_pending_jobs": args.max_pending,
                         "agent": "real LangGraph agent, deterministic mode (no model provider)",
                         "mcp": "real stdio MCP subprocess(es)", "encoder": "MiniLM-L6-v2 (offline)",
                         "dataset": "data/profiles.json + outputs/retrieval_index (frozen)",
                         "briefs": [b["id"] for b in BRIEFS], "sessions_per_phase": args.sessions},
              "server_startup_to_ready_s": round(startup, 2),
              "idle_rss_mib_after_start": round(idle_rss_after_start / 2 ** 20, 1), "phases": {}}
    try:
        for phase in ("cold", "warm"):
            cpu0, t = sampler.cpu_seconds(), time.time()
            sampler.peak_rss = 0
            items = submit_batch(server.base, args.sessions)
            rows = collect(server.base, items)
            wall = time.time() - t
            stats = phase_stats(rows, wall)
            for row in rows:
                result.setdefault("qualified_by_brief", {}).setdefault(row["brief"], [])
                if row["qualified"] not in result["qualified_by_brief"][row["brief"]]:
                    result["qualified_by_brief"][row["brief"]].append(row["qualified"])
            stats["cpu_seconds"] = round(sampler.cpu_seconds() - cpu0, 2)
            stats["cpu_utilization_cores"] = round(stats["cpu_seconds"] / wall, 2)
            stats["peak_process_tree_rss_mib"] = round(sampler.peak_rss / 2 ** 20, 1)
            stats["rss_mib_after_phase"] = round(sampler.sample() / 2 ** 20, 1)
            result["phases"][phase] = stats
            time.sleep(1)
        result["overall_peak_process_tree_rss_mib"] = round(
            max(p["peak_process_tree_rss_mib"] for p in result["phases"].values()), 1)
        result["peak_process_count"] = sampler.peak_processes
        result["distinct_mcp_pids_observed_by_sampler"] = len(sampler.mcp_pids)
        result["events"] = summarize_events(read_events(metrics))
        result["rss_series_mib"] = [(t_, round(r / 2 ** 20, 1)) for t_, r in sampler.rss_series[::5]]
    finally:
        sampler.stop()
        server.stop()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    result["whole_run_cpu_seconds_getrusage_children"] = round(usage.ru_utime + usage.ru_stime, 2)
    out = Path(args.out) / f"benchmark_{args.label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k not in {"rss_series_mib", "hardware"}},
                     indent=2)[:6000])
    print("written", out)


if __name__ == "__main__":
    main()

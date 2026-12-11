"""Reproducible HTTP load tests against a REAL running TalentScout server (uvicorn subprocess).

Workloads (all deterministic agent: no model provider, so infrastructure behaviour is isolated):
  A  API traffic         session create / inspect / results / traces (no agent execution)
  B  Agent execution     independent recruiting sessions: admission, queue wait, active, completion
  C  Approval contention concurrent approvals of ONE proposal -> exactly one approved shortlist
  D  Overload + recovery capacity deliberately exceeded -> explicit 503s, bounded memory, recovery

    PYTHONPATH=.:src python -m scripts.loadtest_http --out outputs/slice6/loadtest.json

Bounded by design: at most 50 concurrent client threads and ~200 agent sessions in total; no model
instances beyond the server's own worker slots. It is a local capacity probe, NOT a production claim.
"""
import argparse
import json
import platform
import shutil
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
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
from scripts.slice5_common import ALICE, BOB, Server

BRIEFS = {b["id"]: b["text"] for b in json.loads((ROOT / "data/briefs.json").read_text())}
EXEC_BRIEFS = ("B001", "B003", "B004")
LEVELS = (1, 5, 10, 25, 50)


class Client:
    """One httpx connection pool per worker thread, recording latency and status per request."""

    def __init__(self, base: str):
        self.base = base
        self.local = threading.local()
        self.records: list[dict] = []
        self.lock = threading.Lock()

    def http(self) -> httpx.Client:
        if not hasattr(self.local, "c"):
            self.local.c = httpx.Client(base_url=self.base, timeout=60,
                                        limits=httpx.Limits(max_connections=4))
        return self.local.c

    def req(self, kind: str, method: str, path: str, *, headers=None, body=None) -> httpx.Response | None:
        h = {**(headers or ALICE)}
        if method == "POST":
            h["Idempotency-Key"] = "lt-" + uuid.uuid4().hex
        started = time.perf_counter()
        try:
            r = self.http().request(method, path, json=body, headers=h)
            status, code = r.status_code, None
            if status >= 400:
                try:
                    code = r.json()["error"]["code"]
                except Exception:  # noqa: BLE001
                    code = "unparsed"
        except httpx.HTTPError as exc:
            r, status, code = None, 0, type(exc).__name__
        with self.lock:
            self.records.append({"kind": kind, "status": status, "code": code,
                                 "latency_s": time.perf_counter() - started,
                                 "retry_after": (r.headers.get("retry-after") if r is not None else None)})
        return r

    def take(self) -> list[dict]:
        with self.lock:
            out, self.records = self.records, []
        return out


def classify(records: list[dict], expected: set[tuple[int, str | None]]) -> dict:
    """Split outcomes into success / expected rejection / unexpected failure."""
    by_status = Counter(str(r["status"]) for r in records)
    ok = sum(1 for r in records if 200 <= r["status"] < 300)
    expected_rej = sum(1 for r in records if (r["status"], r["code"]) in expected)
    unexpected = [r for r in records if not (200 <= r["status"] < 300)
                  and (r["status"], r["code"]) not in expected]
    return {"submitted": len(records), "successful": ok, "expected_rejections": expected_rej,
            "unexpected_failures": len(unexpected),
            "unexpected_examples": [{"status": r["status"], "code": r["code"], "kind": r["kind"]}
                                    for r in unexpected[:5]],
            "http_status_distribution": dict(sorted(by_status.items()))}


def latency_by_kind(records: list[dict]) -> dict:
    kinds: dict[str, list[float]] = {}
    for r in records:
        kinds.setdefault(r["kind"], []).append(r["latency_s"])
    return {k: describe(v) for k, v in sorted(kinds.items())} | {"ALL": describe([r["latency_s"] for r in records])}


# ------------------------------------------------------------------------------------- workloads
def workload_a(client: Client, level: int, iterations: int) -> dict:
    """Per virtual user: create session, then inspect/results/traces repeatedly (no execution)."""
    violations = []
    shared_sessions: list[str] = []

    def user(i):
        r = client.req("create_session", "POST", "/api/v1/sessions",
                       body={"brief_text": BRIEFS[EXEC_BRIEFS[i % 3]]})
        if r is None or r.status_code != 201:
            return
        sid = r.json()["id"]
        shared_sessions.append(sid)
        for _ in range(iterations):
            client.req("get_session", "GET", f"/api/v1/sessions/{sid}")
            client.req("get_results", "GET", f"/api/v1/sessions/{sid}/results")
            client.req("get_traces", "GET", f"/api/v1/sessions/{sid}/traces?limit=50")
        other = client.req("cross_recruiter_read", "GET", f"/api/v1/sessions/{sid}", headers=BOB)
        if other is not None and other.status_code == 200:
            violations.append(sid)  # another recruiter could read it: authorization violation
    started = time.time()
    with ThreadPoolExecutor(level) as pool:
        list(pool.map(user, range(max(level, 2) * 1)))
    wall = time.time() - started
    records = client.take()
    expected = {(404, "not_found")}  # the cross-recruiter probe must be refused
    result = classify([r for r in records if r["kind"] != "cross_recruiter_read"], set())
    probes = [r for r in records if r["kind"] == "cross_recruiter_read"]
    return {**result, "wall_seconds": round(wall, 2),
            "requests_per_second": round(len(records) / wall, 1) if wall else None,
            "latency": latency_by_kind([r for r in records if r["kind"] != "cross_recruiter_read"]),
            "authorization_probes": {"sent": len(probes),
                                     "refused_404": sum(1 for r in probes if (r["status"], r["code"]) in expected),
                                     "authorization_violations": len(violations)}}


def run_sessions(client: Client, count: int, brief_id: str | None = None) -> list[dict]:
    def one(i):
        brief = BRIEFS[brief_id or EXEC_BRIEFS[i % 3]]
        r = client.req("create_session", "POST", "/api/v1/sessions", body={"brief_text": brief})
        if r is None or r.status_code != 201:
            return {"session": None}
        sid = r.json()["id"]
        t0 = time.time()
        e = client.req("start_execution", "POST", f"/api/v1/sessions/{sid}/executions", body={})
        return {"session": sid, "admit_status": e.status_code if e is not None else 0,
                "execution": (e.json().get("id") if e is not None and e.status_code == 202 else None),
                "admitted_at": t0}
    with ThreadPoolExecutor(min(count, 50)) as pool:
        return list(pool.map(one, range(count)))


def await_executions(base: str, items: list[dict], timeout: float = 600) -> list[dict]:
    deadline, out = time.monotonic() + timeout, []
    with httpx.Client(base_url=base, timeout=30) as http:
        for item in items:
            if not item.get("execution"):
                continue
            while True:
                s = http.get(f"/api/v1/sessions/{item['session']}", headers=ALICE).json()
                if s["state"] in {"AWAITING_SHORTLIST_APPROVAL", "FAILED", "AWAITING_CLARIFICATION"}:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(item["session"])
                time.sleep(0.15)
            ex = http.get(f"/api/v1/sessions/{item['session']}/executions/{item['execution']}",
                          headers=ALICE).json()
            out.append({**item, "final_state": s["state"], "created": parse_ts(ex["created_at"]),
                        "started": parse_ts(ex["started_at"]), "finished": parse_ts(ex["finished_at"])})
    return out


def workload_b(client: Client, base: str, level: int) -> dict:
    t0 = time.time()
    items = run_sessions(client, level)
    admitted = [i for i in items if i.get("execution")]
    done = await_executions(base, admitted)
    wall = time.time() - t0
    records = client.take()
    ok = [d for d in done if d["final_state"] == "AWAITING_SHORTLIST_APPROVAL" and d["finished"]]
    classes = classify(records, {(503, "overloaded")})
    return {**classes, "executions_admitted": len(admitted), "executions_completed": len(ok),
            "executions_failed": len(done) - len(ok), "wall_seconds": round(wall, 2),
            "completed_jobs_per_minute": round(len(ok) / wall * 60, 1) if wall else None,
            "admission_latency": describe([r["latency_s"] for r in records if r["kind"] == "start_execution"]),
            "queue_wait_s": describe([d["started"] - d["created"] for d in ok]),
            "active_execution_s": describe([d["finished"] - d["started"] for d in ok]),
            "end_to_end_job_completion_s": describe([d["finished"] - d["created"] for d in ok]),
            "peak_active_workers": peak_concurrency([(d["started"], d["finished"]) for d in ok]),
            "peak_queue_depth": peak_concurrency([(d["created"], d["started"]) for d in ok]),
            "http_latency": latency_by_kind(records)}


def make_proposal(client: Client, base: str) -> tuple[str, dict]:
    items = run_sessions(client, 1, brief_id="B003")  # B003 yields 5 qualified candidates
    done = await_executions(base, items)
    sid = items[0]["session"]
    with httpx.Client(base_url=base, timeout=30) as http:
        s = http.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()
        proposal = http.get(f"/api/v1/sessions/{sid}/proposals/{s['active_proposal_id']}", headers=ALICE).json()
    assert done and done[0]["final_state"] == "AWAITING_SHORTLIST_APPROVAL"
    client.take()
    return sid, proposal


def workload_c(client: Client, base: str, level: int) -> dict:
    sid, proposal = make_proposal(client, base)
    body = {"proposal_version": proposal["version"], "content_hash": proposal["content_hash"],
            "requirement_version": proposal["requirement_version"]}
    path = f"/api/v1/sessions/{sid}/proposals/{proposal['id']}/approve"
    barrier = threading.Barrier(level)

    def attempt(i):
        barrier.wait()  # release all requests together
        headers = BOB if i % 5 == 4 else ALICE  # some attempts come from a different recruiter
        client.req("approve_bob" if headers is BOB else "approve", "POST", path, headers=headers, body=body)
    with ThreadPoolExecutor(level) as pool:
        list(pool.map(attempt, range(level)))
    records = client.take()
    # let the (single) MCP save settle, then count persisted shortlists
    deadline = time.monotonic() + 30
    shortlists = []
    with httpx.Client(base_url=base, timeout=30) as http:
        while time.monotonic() < deadline:
            res = http.get(f"/api/v1/sessions/{sid}/results", headers=ALICE).json()
            shortlists = res["approved_shortlists"]
            if shortlists and res["session_state"] == "COMPLETED":
                break
            time.sleep(0.2)
    alice = [r for r in records if r["kind"] == "approve"]
    bob = [r for r in records if r["kind"] == "approve_bob"]
    winners = [r for r in alice if r["status"] in (200, 202)]
    violations = [r for r in bob if r["status"] != 404]
    return {"concurrent_requests": level, "alice_requests": len(alice), "other_recruiter_requests": len(bob),
            "http_status_distribution_alice": dict(sorted(Counter(str(r["status"]) for r in alice).items())),
            "http_status_codes_alice": dict(Counter(f"{r['status']}:{r['code']}" for r in alice)),
            "approvals_accepted_200_202": len(winners),
            "persisted_approved_shortlists": len(shortlists),
            "duplicate_shortlists": max(0, len(shortlists) - 1),
            "authorization_violations": len(violations),
            "unexpected_failures": sum(1 for r in alice if r["status"] not in (200, 202, 409)),
            "exactly_one_shortlist": len(shortlists) == 1 and len(winners) >= 1,
            "latency": describe([r["latency_s"] for r in records])}


def workload_d(settings: dict, work: Path) -> dict:
    """Capacity deliberately exceeded on a dedicated server: 2 workers, queue of 6, slowed jobs."""
    server = Server(work / "d.db", work / "d.log")
    metrics = work / "d_events.jsonl"
    server.start(metrics_file=metrics, **settings)
    sampler = TreeSampler(server.proc.pid).start()
    client = Client(server.base)
    try:
        idle = sampler.sample()
        sampler.peak_rss = 0
        burst = 60
        sids = []
        with ThreadPoolExecutor(25) as pool:  # create sessions first so only admission is contended
            list(pool.map(lambda i: sids.append(client.req(
                "create_session", "POST", "/api/v1/sessions", body={"brief_text": BRIEFS["B003"]}).json()["id"]),
                range(burst)))
        client.take()
        statuses = []
        with ThreadPoolExecutor(burst) as pool:
            def start(sid):
                r = client.req("start_execution", "POST", f"/api/v1/sessions/{sid}/executions", body={})
                statuses.append((sid, r.status_code if r is not None else 0,
                                 r.headers.get("retry-after") if r is not None else None))
            list(pool.map(start, sids))
        records = client.take()
        admitted = [s for s, code, _ in statuses if code == 202]
        rejected = [(s, ra) for s, code, ra in statuses if code == 503]
        queue_cap = settings["max_pending_jobs"]
        peak_pending = None
        with httpx.Client(base_url=server.base, timeout=30) as http:
            peak_pending = http.get("/health/resources", headers=ALICE).json()["queue"]["jobs_by_status"]
        done = await_executions(server.base, [{"session": s, "execution": e} for s, e in
                                              [(s, _execution_id(server.base, s)) for s in admitted]])
        burst_rss = sampler.peak_rss
        # recovery: the rejected requests succeed once demand has fallen
        retry_ok = 0
        retry_set = rejected[:queue_cap]  # demand now fits within capacity
        for sid, _ in retry_set:
            r = client.req("retry_start", "POST", f"/api/v1/sessions/{sid}/executions", body={})
            retry_ok += int(r is not None and r.status_code == 202)
        recovered = await_executions(server.base, [{"session": s, "execution": _execution_id(server.base, s)}
                                                   for s, _ in retry_set])
        classes = classify(records, {(503, "overloaded")})
        return {"configuration": settings, "burst_requests": burst, "admitted_202": len(admitted),
                "rejected_503_overloaded": len(rejected),
                "retry_after_values": sorted({ra for _, ra in rejected if ra}),
                **classes, "queue_cap": queue_cap,
                "admitted_never_exceeds_cap_plus_workers": len(admitted) <= queue_cap + settings["worker_count"],
                "jobs_by_status_right_after_burst": peak_pending,
                "admitted_completed": sum(1 for d in done if d["final_state"] == "AWAITING_SHORTLIST_APPROVAL"),
                "idle_rss_mib": round(idle / 2 ** 20, 1), "peak_rss_mib_during_burst": round(burst_rss / 2 ** 20, 1),
                "rss_growth_mib": round((burst_rss - idle) / 2 ** 20, 1),
                "recovery": {"retried": len(retry_set), "accepted_after_demand_fell": retry_ok,
                             "completed": sum(1 for d in recovered if d["final_state"] ==
                                              "AWAITING_SHORTLIST_APPROVAL")},
                "events": summarize_events(read_events(metrics))}
    finally:
        sampler.stop()
        server.stop()


def _execution_id(base: str, sid: str) -> str:
    with httpx.Client(base_url=base, timeout=30) as http:
        return http.get(f"/api/v1/sessions/{sid}", headers=ALICE).json()["current_execution_id"]


# ------------------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "outputs/slice6/loadtest.json"))
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--max-pending", type=int, default=64)
    ap.add_argument("--levels", default=",".join(map(str, LEVELS)))
    ap.add_argument("--no-reuse", action="store_true", help="Slice 5 per-job lifecycle for comparison")
    ap.add_argument("--skip-overload", action="store_true")
    args = ap.parse_args()
    levels = [int(x) for x in args.levels.split(",")]
    work = Path(tempfile.mkdtemp(prefix="ts6-load-"))
    metrics = work / "events.jsonl"
    server = Server(work / "load.db", work / "server.log")
    t0 = time.time()
    server.start(metrics_file=metrics, worker_count=args.workers, max_pending_jobs=args.max_pending,
                 reuse_resources=str(not args.no_reuse).lower(), job_lease_seconds=20,
                 default_deadline_seconds=600, max_request_bytes=65536)
    startup = time.time() - t0
    sampler = TreeSampler(server.proc.pid).start()
    client = Client(server.base)
    report = {"hardware": hardware(), "python_platform": platform.platform(),
              "config": {"workers": args.workers, "max_pending_jobs": args.max_pending,
                         "levels": levels, "agent": "real LangGraph agent, deterministic mode",
                         "resource_reuse": not args.no_reuse},
              "server_startup_to_ready_s": round(startup, 2),
              "idle_rss_mib_after_start": round(sampler.sample() / 2 ** 20, 1),
              "workload_A_api_traffic": {}, "workload_B_agent_execution": {},
              "workload_C_approval_contention": {}, "notes": [
                  "Local single-machine probe; not a production capacity claim.",
                  "p95 reported when n>=20 (indicative below); p99 only when n>=100."]}
    try:
        for level in levels:
            sampler.peak_rss = 0
            res = workload_a(client, level, iterations=max(3, 24 // level + 2))
            res["peak_process_tree_rss_mib"] = round(sampler.peak_rss / 2 ** 20, 1)
            report["workload_A_api_traffic"][str(level)] = res
        for index, level in enumerate(levels):
            sampler.peak_rss = 0
            cpu0 = sampler.cpu_seconds()
            res = workload_b(client, server.base, level)
            res["phase"] = "cold (first workload after server start)" if index == 0 else "warm"
            res["peak_process_tree_rss_mib"] = round(sampler.peak_rss / 2 ** 20, 1)
            res["cpu_seconds"] = round(sampler.cpu_seconds() - cpu0, 2)
            report["workload_B_agent_execution"][str(level)] = res
        for level in levels:
            report["workload_C_approval_contention"][str(level)] = workload_c(client, server.base, level)
        with httpx.Client(base_url=server.base, timeout=30) as http:
            health = http.get("/health/resources", headers=ALICE).json()
        report["resources_at_end"] = health
        slots = (health.get("resources") or {}).get("slots", [])
        caches = [s["caches"] for s in slots if s.get("caches")]
        if caches:
            def rate(h, m):
                return round(h / (h + m), 3) if (h + m) else None
            totals = {k: sum(c[k] for c in caches) for k in caches[0]}
            report["cache_hit_rates"] = {
                "profile_vector_cache": rate(totals["profile_vector_hits"], totals["profile_vector_misses"]),
                "assessment_cache": rate(totals["assessment_cache_hits"], totals["assessment_cache_misses"]),
                "embedding_cache": rate(totals["embedding_cache_hits"], totals["embedding_cache_generated"]),
                "raw_counts": totals}
        report["overall_peak_process_tree_rss_mib"] = round(sampler.peak_rss / 2 ** 20, 1)
        report["peak_process_count"] = sampler.peak_processes
    finally:
        sampler.stop()
        server.stop()
    report["events"] = summarize_events(read_events(metrics))
    if not args.skip_overload:
        report["workload_D_overload_and_recovery"] = workload_d(
            {"worker_count": 2, "max_pending_jobs": 6, "debug_step_delay_seconds": 0.4,
             "reuse_resources": str(not args.no_reuse).lower(), "job_lease_seconds": 20}, work)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"load test report written to {out}")
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

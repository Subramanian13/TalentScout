"""Shared measurement helpers for the Slice 6 benchmarks (process-tree sampling, stats, metadata)."""
import json
import platform
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]


def hardware() -> dict:
    def sysctl(name):
        try:
            return subprocess.check_output(["sysctl", "-n", name], text=True).strip()
        except Exception:  # noqa: BLE001
            return None
    return {"cpu": sysctl("machdep.cpu.brand_string") or platform.processor(),
            "logical_cpus": psutil.cpu_count(), "physical_cpus": psutil.cpu_count(logical=False),
            "memory_gib": round(psutil.virtual_memory().total / 2 ** 30, 1),
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": sys.version.split()[0], "recorded_at": datetime.now().astimezone().isoformat()}


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * q
    low, high = int(index), min(int(index) + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def describe(values: list[float], unit: str = "s") -> dict:
    n = len(values)
    if not n:
        return {"n": 0}
    out = {"n": n, "unit": unit, "min": round(min(values), 3), "p50": round(percentile(values, .5), 3),
           "mean": round(statistics.fmean(values), 3), "p95": round(percentile(values, .95), 3),
           "max": round(max(values), 3)}
    out["p99"] = round(percentile(values, .99), 3) if n >= 100 else None
    if n < 100:
        out["p99_note"] = f"not reported: n={n} < 100"
    if n < 20:
        out["p95_note"] = f"indicative only: n={n} < 20"
    return out


class TreeSampler:
    """Samples RSS and CPU of a process and all its descendants."""

    def __init__(self, pid: int, interval: float = 0.2):
        self.root = psutil.Process(pid)
        self.interval = interval
        self.peak_rss = 0
        self.peak_processes = 0
        self.samples = 0
        self.mcp_pids: set[int] = set()
        self.cpu_by_pid: dict[int, float] = {}
        self.rss_series: list[tuple[float, int]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._t0 = time.monotonic()

    def _loop(self):
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.interval)

    def sample(self) -> int:
        try:
            procs = [self.root, *self.root.children(recursive=True)]
        except psutil.Error:
            return 0
        total = 0
        for proc in procs:
            try:
                total += proc.memory_info().rss
                times = proc.cpu_times()
                self.cpu_by_pid[proc.pid] = max(self.cpu_by_pid.get(proc.pid, 0.0),
                                                times.user + times.system)
                if "talentscout.mcp_tools" in " ".join(proc.cmdline()):
                    self.mcp_pids.add(proc.pid)
            except psutil.Error:
                continue
        self.samples += 1
        self.peak_rss = max(self.peak_rss, total)
        self.peak_processes = max(self.peak_processes, len(procs))
        self.rss_series.append((round(time.monotonic() - self._t0, 2), total))
        return total

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2)

    def cpu_seconds(self) -> float:
        """Cumulative CPU of every process observed in the tree (psutil reports no child CPU on
        macOS, so each pid's last sampled cpu_times is summed; short-lived processes are captured
        up to their final 0.2 s sample)."""
        return sum(self.cpu_by_pid.values())


def read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summarize_events(events: list[dict]) -> dict:
    def elapsed(name):
        return [e["elapsed_ms"] / 1000 for e in events if e["event"] == name]
    return {
        "minilm_initializations": sum(1 for e in events if e["event"] == "minilm_init"),
        "minilm_init_seconds": describe(elapsed("minilm_init")),
        "index_loads": sum(1 for e in events if e["event"] == "index_load"),
        "index_load_seconds": describe(elapsed("index_load")),
        "mcp_processes_ready": len({e["pid"] for e in events if e["event"] == "mcp_process_ready"}),
        "mcp_service_load_seconds": describe(elapsed("mcp_service_load")),
        "mcp_client_connect_seconds": describe(elapsed("mcp_client_connect")),
        "mcp_client_connects": sum(1 for e in events if e["event"] == "mcp_client_connect"),
    }


def parse_ts(value: str | None) -> float | None:
    return datetime.fromisoformat(value).timestamp() if value else None


def peak_concurrency(intervals: list[tuple[float, float]]) -> int:
    points = sorted([(a, 1) for a, _ in intervals] + [(b, -1) for _, b in intervals],
                    key=lambda p: (p[0], p[1]))
    peak = cur = 0
    for _, delta in points:
        cur += delta
        peak = max(peak, cur)
    return peak

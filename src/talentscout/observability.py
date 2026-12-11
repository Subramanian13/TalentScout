"""Minimal, dependency-free process metrics: counters plus an optional JSONL event sink.

Setting ``TALENTSCOUT_METRICS_FILE`` makes every process (API, MCP subprocesses) append one JSON
line per event, which is how the benchmarks count model initialisations and MCP processes across a
process tree without trusting any single process's memory. Events carry no candidate or credential
data. With the variable unset, ``emit`` only updates in-process counters.
"""
import json
import os
import threading
import time
from collections import Counter
from contextlib import contextmanager

_counters: Counter = Counter()
_lock = threading.Lock()


def emit(event: str, **fields) -> None:
    with _lock:
        _counters[event] += 1
    path = os.environ.get("TALENTSCOUT_METRICS_FILE")
    if not path:
        return
    line = json.dumps({"t": time.time(), "pid": os.getpid(), "event": event, **fields},
                      default=str) + "\n"
    try:  # O_APPEND single small write: atomic enough across processes on POSIX
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except OSError:
        pass  # metrics must never break the application


@contextmanager
def timed(event: str, **fields):
    started = time.perf_counter()
    try:
        yield
    finally:
        emit(event, elapsed_ms=round((time.perf_counter() - started) * 1000, 2), **fields)


def counters() -> dict[str, int]:
    with _lock:
        return dict(_counters)

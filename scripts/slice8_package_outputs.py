"""Slice 8: assemble submission/outputs (deliverable 3) from the generated outputs/ tree (which is git-ignored scratch space).
Current = final V2.3.1 runtime; historical = earlier slices, labelled and kept unchanged. Databases, caches and server logs are excluded.
Run: PYTHONPATH=.:src .venv/bin/python -m scripts.slice8_package_outputs"""
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC, DST = ROOT / "outputs", ROOT / "submission/outputs"
EXCLUDE_SUFFIX = {".db", ".log"}
CURRENT = {  # destination -> source (V2.3.1 runtime, deterministic mode unless stated)
    "current/five_briefs": "slice8/briefs",
    "current/http_recovery_approval": "slice8/http_recovery_approval",
    "current/http_feedback": "slice8/http_feedback",
    "current/http_preferences": "slice8/http_preferences",
    "current/smoke_deterministic": "slice8/smoke_deterministic",
    "current/smoke_live_v2_3_1": "slice8/smoke_live",
}
EVALUATION = {
    "evaluation/v2_3_independent": "slice74/validation2",
    "evaluation/v2_3_diagnostic": "slice74",
    "evaluation/v2_3_live_http_before_refactor": "slice74/live_http",
    "evaluation/v2_2_validation_historical": "slice73",
}
HISTORICAL = {  # Slice 4-6 traces from earlier engines; kept for the record
    "historical/slice4_agent_traces": [f"agent_B00{i}_deterministic.json" for i in range(1, 6)] + [
        "agent_B005_resumed.json", "agent_failure_recovery.json", "agent_feedback_demo.json", "agent_B001_live.json", "mcp_demo.json"],
    "historical/original_held_out": ["slice7/held_out_predictions.json", "slice7/held_out_metrics.json"],
    "historical/slice5_http_demo": "slice5_demo",
    "historical/slice5_feedback_demo": "slice5_demo_feedback",
    "historical/slice6_preferences_demo": "slice6_demo_preferences",
}


def copy(src: Path, dst: Path) -> None:
    if src.is_dir():
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src)
            if p.is_file() and p.suffix not in EXCLUDE_SUFFIX and not {"cache", "diagnostics"} & set(rel.parts) and not ({"live_http", "validation2"} & set(rel.parts[:1])):
                (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst / rel)
    elif src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def main() -> None:
    kept = {n: (DST / n).read_text() for n in ("INDEX.md",) if (DST / n).exists()}  # hand-written, not generated
    shutil.rmtree(DST, ignore_errors=True)
    for group in (CURRENT, EVALUATION):
        for dst, src in group.items():
            copy(SRC / src, DST / dst)
    for dst, src in HISTORICAL.items():
        for name in ([src] if isinstance(src, str) else src):
            copy(SRC / name, DST / dst / name if isinstance(src, list) else DST / dst)
    # the V2.2 historical folder must not drag in later slices' large caches; keep only result files
    for big in list((DST / "evaluation/v2_2_validation_historical").rglob("*")):
        if big.is_file() and big.stat().st_size > 8_000_000:
            big.unlink()
    DST.mkdir(parents=True, exist_ok=True)
    for name, text in kept.items():
        (DST / name).write_text(text)
    inventory = {str(p.relative_to(DST)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(DST.rglob("*")) if p.is_file()
                 and p.name not in ("CHECKSUMS.json", "INDEX.md")}
    (DST / "CHECKSUMS.json").write_text(json.dumps(inventory, indent=1) + "\n")
    print(len(inventory), "files")


if __name__ == "__main__":
    main()

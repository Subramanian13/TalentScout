"""Slice 7: live agent traces for the five hiring-brief categories (plus a deterministic-planner run of the
same code for comparison). Simulated recruiter responses are labelled. No strategy is hardcoded per brief.

Run:  PYTHONPATH=.:src HF_HUB_OFFLINE=1 .venv/bin/python -m scripts.slice7_live_agents [--briefs B001 ...]
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice7/agents"
SIMULATED_ANSWER = ("SIMULATED recruiter response: no minimum seniority; AI product experience is the "
                    "priority and the role may be remote.")


def run(args: list[str]) -> dict:
    proc = subprocess.run([sys.executable, "-m", "scripts.run_agent", *args], cwd=ROOT,
                          capture_output=True, text=True, check=False)
    if proc.returncode:
        raise SystemExit(proc.stderr[-2000:])
    return json.loads(proc.stdout[proc.stdout.index("{"):])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--briefs", nargs="+", default=["B001", "B002", "B003", "B004", "B005"])
    parser.add_argument("--max-model-calls", default="24")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {}
    for bid in args.briefs:
        for mode in ("deterministic", "live"):
            path = OUT / f"{bid}_{mode}.json"
            common = ["--brief-id", bid, "--mode", mode, "--max-model-calls", args.max_model_calls,
                      "--output", str(path)]
            result = run(common)
            clarified = False
            if result["status"] == "AWAITING_CLARIFICATION":
                clarified = True
                result = run(["--mode", mode, "--resume", str(path), "--clarification-response",
                              SIMULATED_ANSWER, "--max-model-calls", args.max_model_calls,
                              "--output", str(path)])
            summary[f"{bid}_{mode}"] = {**{k: result[k] for k in ("status", "stop_reason", "qualified",
                                                                  "provisional", "usage")},
                                        "clarification_simulated": clarified,
                                        "provider_usage": result.get("provider_usage") and {
                                            k: v for k, v in result["provider_usage"].items() if k != "requests"}}
            print(bid, mode, json.dumps(summary[f"{bid}_{mode}"])[:300], flush=True)
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()

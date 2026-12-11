"""Slice 8: regenerate the five-brief outputs with the FINAL V2.3.1 runtime (deterministic mode, no credentials, no cost).

Covers: all five original briefs (B001-B005; B002 vague -> clarification, B004 hard-to-fill -> adaptive search, B005 transferable),
clarification resume, recruiter feedback, one-time tool-failure recovery, then the three HTTP demonstrations (SIGKILL + restart
recovery, clarification, approval, feedback and preferences). Historical outputs under outputs/ are never overwritten.
Run: PYTHONPATH=.:src .venv/bin/python -m scripts.slice8_five_briefs"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/slice8/briefs"
ENV = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
    ENV.pop(key, None)  # the deterministic runs must work without credentials


def agent(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "scripts.run_agent", "--mode", "deterministic", *args], cwd=ROOT, env=ENV, check=True,
                   stdout=subprocess.DEVNULL)


def demo(module: str, out: str) -> None:
    subprocess.run([sys.executable, "-m", module], cwd=ROOT, env={**ENV, "TALENTSCOUT_DEMO_OUT": out}, check=True,
                   stdout=subprocess.DEVNULL)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for brief in ("B001", "B002", "B003", "B004", "B005"):
        agent("--brief-id", brief, "--output", str(OUT / f"agent_{brief}_deterministic.json"))
    agent("--resume", str(OUT / "agent_B005_deterministic.json"), "--brief-id", "B005", "--clarification-response",
          "SIMULATED recruiter: RabbitMQ and Kotlin are transferable only; mandatory depth remains",
          "--output", str(OUT / "agent_B005_resumed.json"))
    # the feedback demo uses the Slice 4 brief text (a brief that needs no clarification) so the feedback is actually exercised
    agent("--brief-text", "Must have production RabbitMQ and Azure ownership.", "--feedback", "Prioritize stronger production ownership",
          "--output", str(OUT / "agent_feedback_demo.json"))
    agent("--brief-id", "B001", "--inject-tool-failure", "--output", str(OUT / "agent_failure_recovery.json"))
    demo("scripts.demo_slice5", "outputs/slice8/http_recovery_approval")
    demo("scripts.demo_slice5_feedback", "outputs/slice8/http_feedback")
    demo("scripts.demo_slice6_preferences", "outputs/slice8/http_preferences")
    print("done")


if __name__ == "__main__":
    main()

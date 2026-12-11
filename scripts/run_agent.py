"""Slice 4 CLI: adaptive LangGraph agent over a persistent MCP stdio session."""
import argparse
import asyncio
import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from talentscout.agent.graph import RecruitingAgent
from talentscout.agent.mcp_client import MCPToolClient
from talentscout.agent.policy import apply_feedback
from talentscout.agent.state import AgentLimits, initial_state
from talentscout.config import Settings
from talentscout.domain.ports import PermanentPortError, RetryablePortError
from talentscout.infrastructure.models.openai_compatible import OpenAICompatibleProvider

ROOT = Path(__file__).resolve().parents[1]
def provider_settings() -> Settings:
    """Read only TalentScout's private .env and process environment."""
    settings = Settings(_env_file=ROOT / ".env")
    if not settings.llm_api_key.get_secret_value():
        raise ValueError("Set LLM_API_KEY in TalentScout .env")
    return settings


def brief_text(brief_id: str | None, supplied: str | None) -> str:
    if supplied:
        return supplied
    briefs = {item["id"]: item["text"] for item in json.loads((ROOT / "data/briefs.json").read_text())}
    if brief_id not in briefs:
        raise ValueError("choose a known --brief-id or supply --brief-text")
    return briefs[brief_id]


async def connectivity_check() -> dict:
    provider = OpenAICompatibleProvider(provider_settings())
    try:
        payload, usage = await provider.complete_json([
            {"role": "system", "content": "Return a small JSON object with status set to ok."},
            {"role": "user", "content": "Connectivity check. Return JSON."}],
            max_output_tokens=300, timeout=20)
        return {"connected": payload.get("status") == "ok", "model": provider.model_id,
                "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                "estimated_cost_usd": usage.estimated_cost_usd,
                "latency_ms": usage.elapsed_ms, "attempts": usage.attempts}
    finally:
        await provider.close()


async def execute(args):
    if args.check_openai:
        try:
            result = await connectivity_check()
        except (PermanentPortError, RetryablePortError, ValueError) as exc:
            result = {"connected": False, "model": "gpt-5-mini",
                      "error_type": type(exc).__name__, "error": str(exc)[:100]}
        print(json.dumps(result, indent=2))
        return
    provider = None
    if args.mode == "live":
        provider = OpenAICompatibleProvider(provider_settings())
    if args.resume:
        state = json.loads(args.resume.read_text())
        state["execution_id"] = uuid.uuid4().hex
        state["started_at"] = datetime.now(UTC).isoformat()
        if args.clarification_response:
            state["clarification_responses"] = {state["clarification_questions"][0]: args.clarification_response}
            state["status"] = "RUNNING"
            state["stop_reason"] = None
        if args.feedback:
            state = apply_feedback(state, args.feedback)
    else:
        state = initial_state(brief_text(args.brief_id, args.brief_text),
                              args.session_id or uuid.uuid4().hex,
                              uuid.uuid4().hex,
                              AgentLimits(max_steps=args.max_steps, max_search_calls=args.max_search_calls,
                                          max_assessments=args.max_assessments,
                                          max_model_calls=args.max_model_calls))
        if args.feedback:
            state = apply_feedback(state, args.feedback)
    try:
        async with MCPToolClient(ROOT) as client:
            if args.inject_tool_failure:
                original_call = client.call
                failed = False
                async def fail_once(name, arguments):
                    nonlocal failed
                    if name == "search_candidates" and not failed:
                        failed = True
                        raise TimeoutError("simulated one-time search timeout")
                    return await original_call(name, arguments)
                client.call = fail_once
            agent = RecruitingAgent(client, ROOT, model=provider, strict_live=args.mode == "live")
            try:
                graph_started = time.perf_counter()
                outcome = await agent.run(state)
                outcome["graph_latency_ms"] = round((time.perf_counter() - graph_started) * 1000, 1)
                outcome["execution_latency_ms"] = round((datetime.now(UTC) -
                    datetime.fromisoformat(outcome["started_at"])).total_seconds() * 1000, 1)
                outcome["execution_mode"] = ("live_openai" if args.mode == "live" and agent.model_available
                                             else "deterministic_fallback_after_provider_failure"
                                             if args.mode == "live" else "deterministic_demo")
                if provider:
                    outcome["provider_usage"] = {
                        "http_requests": provider.http_requests,
                        "reported_input_tokens": provider.reported_input_tokens,
                        "reported_output_tokens": provider.reported_output_tokens,
                        "usage_missing_responses": provider.usage_missing_responses,
                        "estimated_cost_usd": provider.estimated_cost_usd,
                        "requests": provider.request_stats,
                    }
            finally:
                agent.close()
    finally:
        if provider:
            await provider.close()
    output = args.output or ROOT / "outputs" / f"agent_{args.brief_id or 'custom'}_{args.mode}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(outcome, indent=2, default=str) + "\n")
    print(json.dumps({"output": str(output), "mode": outcome["execution_mode"], "status": outcome["status"],
                      "stop_reason": outcome["stop_reason"], "qualified": len(outcome["qualified"]),
                      "provisional": len(outcome["provisional"]), "usage": outcome["usage"],
                      "provider_usage": outcome.get("provider_usage"),
                      "execution_latency_ms": outcome["execution_latency_ms"]}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--brief-id")
    parser.add_argument("--brief-text")
    parser.add_argument("--mode", choices=["live", "deterministic"], default="live")
    parser.add_argument("--check-openai", action="store_true")
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--clarification-response")
    parser.add_argument("--feedback")
    parser.add_argument("--inject-tool-failure", action="store_true")
    parser.add_argument("--session-id")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--max-search-calls", type=int, default=4)
    parser.add_argument("--max-assessments", type=int, default=40)
    parser.add_argument("--max-model-calls", type=int, default=8)
    parser.add_argument("--output", type=Path)
    asyncio.run(execute(parser.parse_args()))

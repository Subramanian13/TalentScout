"""Independent MCP stdio transport demonstration."""
import argparse
import asyncio
import json
from pathlib import Path

from talentscout.agent.mcp_client import MCPToolClient

ROOT = Path(__file__).resolve().parents[1]


async def main(lexical_test_only: bool = False):
    async with MCPToolClient(ROOT, lexical_test_only=lexical_test_only) as client:
        tools = await client.discover()
        search = await client.call("search_candidates", {"query": "production Kafka Java",
            "strategy": "exact" if lexical_test_only else "hybrid", "top_k": 3})
        ids = [hit["profile_id"] for hit in search["hits"]]
        profiles = await client.call("read_candidate_profiles", {"candidate_ids": ids,
                                                                  "fields": ["id", "city", "jobs"]})
        try:
            await client.call("save_approved_shortlist", {
                "session_id": "demo", "proposal_id": "demo", "requirement_version": 1,
                "approval_reference": "fake", "candidate_ids": ids[:1], "idempotency_key": "demo"})
        except RuntimeError as exc:
            rejection = str(exc)
        else:
            raise AssertionError("unauthorized shortlist save unexpectedly succeeded")
    print(json.dumps({"transport": "stdio", "search_mode": "exact_lexical_test" if lexical_test_only else "hybrid",
                      "tools": tools, "search": search, "profiles": profiles,
                      "unauthorized_save_rejected": rejection}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--lexical-test-only", action="store_true")
    asyncio.run(main(parser.parse_args().lexical_test_only))

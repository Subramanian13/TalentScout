"""Persistent stdio MCP client connection used by the agent."""
import json
import os
import sys
import uuid
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MCPToolError(RuntimeError):
    """The tool ran and reported an error (bad arguments, denial). Permanent: never retried."""


class MCPToolClient:
    def __init__(self, root: Path, *, timeout_seconds: float = 10.0,
                 lexical_test_only: bool = False, extra_env: dict[str, str] | None = None,
                 role: str | None = None, allowed_tools: set[str] | None = None,
                 drop_env: tuple[str, ...] = ()):
        # Least privilege: the agent-facing client can omit the save tool and the database URL.
        self.allowed_tools = allowed_tools or {"search_candidates", "read_candidate_profiles",
                                               "save_approved_shortlist"}
        self.drop_env = drop_env
        self.extra_env = extra_env or {}
        self.role = role
        self.root = root
        self.timeout_seconds = timeout_seconds
        self.lexical_test_only = lexical_test_only
        self.stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self.tag = uuid.uuid4().hex[:12]  # lets a supervisor find THIS client's subprocess by cmdline

    async def __aenter__(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.root / "src")
        for name in self.drop_env:
            env.pop(name, None)
        env.update(self.extra_env)
        if self.role:
            env["TALENTSCOUT_MCP_ROLE"] = self.role
        if self.lexical_test_only:
            env["TALENTSCOUT_MCP_LEXICAL_TEST"] = "1"
        params = StdioServerParameters(command=sys.executable,
                                       args=["-m", "talentscout.mcp_tools", "--client-tag", self.tag],
                                       cwd=self.root, env=env)
        from talentscout.observability import timed
        with timed("mcp_client_connect", role=self.role or "full"):
            streams = await self.stack.enter_async_context(stdio_client(params))
            self.session = await self.stack.enter_async_context(ClientSession(*streams))
            await self.session.initialize()
        return self

    async def __aexit__(self, *args):
        await self.stack.aclose()
        self.session = None

    async def discover(self) -> list[dict]:
        if self.session is None:
            raise RuntimeError("MCP client is not connected")
        response = await self.session.list_tools()
        return [{"name": tool.name, "input_schema": tool.inputSchema} for tool in response.tools]

    async def call(self, name: str, arguments: dict) -> dict:
        if self.session is None:
            raise RuntimeError("MCP client is not connected")
        if name not in self.allowed_tools:
            raise ValueError("tool is not allowlisted")
        response = await self.session.call_tool(name, arguments,
                                                read_timeout_seconds=timedelta(seconds=self.timeout_seconds))
        if response.isError:
            message = " ".join(item.text for item in response.content if item.type == "text")
            raise MCPToolError(message[:300])
        if response.structuredContent:
            value = response.structuredContent
            return value.get("result", value)
        text = next((item.text for item in response.content if item.type == "text"), "{}")
        return json.loads(text)

"""Actual MCP stdio server backed by the same scoped business tool registry."""

import asyncio
import json

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations

from .tools import BusinessTools, TOOLS


def create_server(toolkit: BusinessTools) -> Server:
    server = Server("voiceresolve-business", version="1.0.0",
                    instructions="Tools use the server's verified tenant/principal. Financial data is read-only.")

    @server.list_tools()
    async def list_tools():
        return [
            Tool(name=name, description=spec.description, inputSchema=spec.model.model_json_schema(),
                 annotations=ToolAnnotations(readOnlyHint=not spec.mutation, destructiveHint=False,
                                             idempotentHint=True, openWorldHint=False))
            for name, spec in TOOLS.items()
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict):
        # Validation is shared with the in-process workflow rather than exposing
        # SDK validation diagnostics that can contain arbitrary caller inputs.
        result = await asyncio.to_thread(toolkit.call, name, arguments)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
                              structuredContent=result, isError=not result["ok"])

    return server


async def serve_stdio(toolkit: BusinessTools):
    server = create_server(toolkit)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


async def client_request(credential_path, tenant_id: str, principal_id: str, *,
                         name: str | None = None, arguments: dict | None = None,
                         allow_ticket_create: bool = False) -> dict:
    """Exercise the real SDK client against an isolated local stdio server."""
    import os
    import sys
    from pathlib import Path

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    args = ["-m", "voiceresolve.business", "mcp-server", "--tenant", tenant_id,
            "--principal", principal_id, "--credentials", str(Path(credential_path).resolve())]
    if allow_ticket_create:
        args.append("--allow-ticket-create")
    env = {key: value for key, value in os.environ.items()
           if key.startswith("VOICE_") or key in {"PYTHONPATH", "LOCAL_ONLY", "ALLOW_PAID_PROVIDERS",
                                                  "PSTN_ENABLED", "WHATSAPP_ENABLED", "MONTHLY_EXTERNAL_BUDGET_USD"}}
    # The privileged provisioning DSN is unnecessary in the tool server.
    env.pop("VOICE_BUSINESS_ADMIN_DSN", None)
    params = StdioServerParameters(command=sys.executable, args=args, env=env)
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            if name is None:
                result = await session.list_tools()
                return {"tools": [tool.model_dump(mode="json", exclude_none=True) for tool in result.tools]}
            result = await session.call_tool(name, arguments or {})
            return {"is_error": result.isError, "result": result.structuredContent,
                    "content": [item.model_dump(mode="json") for item in result.content]}

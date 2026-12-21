"""Exercise a running Sam server using the official MCP Python client."""
import asyncio
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main():
    token = Path(".sam/token").read_text().strip()
    url = "http://127.0.0.1:8765/mcp"
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                info = await session.initialize()
                assert info.serverInfo.name == "sam"
                assert {tool.name for tool in (await session.list_tools()).tools} == {
                    "status", "pause", "resume", "set_next_issue"}
                result = await session.call_tool("status", {})
                assert not result.isError and result.structuredContent["online"]
                print(result.structuredContent)
        response = await http.post(url, json={"jsonrpc": "2.0", "id": 7, "method": "events/list"})
        print([e["name"] for e in response.json()["result"]["events"]])


if __name__ == "__main__":
    asyncio.run(main())

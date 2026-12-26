"""MCP startup, discovery and upload-folder boundaries. No tokens or accounts needed."""

import asyncio
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    with tempfile.TemporaryDirectory() as work:
        adapter = Path(__file__).resolve().parents[1] / "agents" / "unitok_mcp.py"
        opts = StdioServerParameters(
            command=sys.executable,
            args=[str(adapter)],
            env={
                "UNITOK_URL": "https://unitok.example.org",
                "UNITOK_UPLOAD_DIR": work,
                "UNITOK_API_KEY": "ut_" + "x" * 48,
            },
        )
        async with (
            stdio_client(opts) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            assert sorted(x.name for x in tools.tools) == [
                "upload_short",
                "upload_status",
            ]
            for name in ("../clip.mp4", "/tmp/clip.mov", "post.txt"):
                result = await session.call_tool("upload_short", {"filename": name})
                assert "error" in result.content[0].text
            print("Local MCP started. Discovery and file boundary checks passed.")


if __name__ == "__main__":
    asyncio.run(main())

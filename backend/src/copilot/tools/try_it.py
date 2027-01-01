"""Start a real session of the tools and call one of them, to try it by hand.

Run with: make tool ROLE=support TOOL=query_orders INPUT='{"sql": "SELECT count(*) FROM orders"}'

Without a tool it shows the tools as a model sees them. It starts the server as a process of its own
and talks to it with the protocol, so it is the same way that another program would take.
"""

import argparse
import asyncio
import json
import os
import sys

from mcp import Client, MCPError, StdioServerParameters
from mcp.types import TextContent


async def _try(role: str, tool: str | None, arguments: dict[str, object], database: str) -> int:
    command = ["-m", "copilot.tools.server", "--role", role]
    if database:
        command += ["--search-database", database]
    # A process gets only a few variables by default. Ours and those of the model cache are added.
    environment = {k: v for k, v in os.environ.items() if k.startswith(("COPILOT_", "HF_"))}
    server = StdioServerParameters(command=sys.executable, args=command, env=environment)
    async with Client(server) as client:
        if tool is None:
            for item in (await client.list_tools()).tools:
                print(f"=== {item.name}\n{item.description}\n")
                print(f"Input: {json.dumps(item.input_schema, indent=1)}\n")
            return 0
        try:
            result = await client.call_tool(tool, arguments)
        except MCPError as error:
            print(f"REFUSED: {error}")
            return 1
    texts = [item.text for item in result.content if isinstance(item, TextContent)]
    print(("ERROR: " if result.is_error else "") + "\n".join(texts))
    return 1 if result.is_error else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m copilot.tools.try_it")
    parser.add_argument("--role", required=True)
    parser.add_argument("--tool")
    parser.add_argument("--input", default="{}", help="the input as JSON")
    parser.add_argument("--search-database", default="")
    arguments = parser.parse_args()
    try:
        values = json.loads(arguments.input or "{}")
    except json.JSONDecodeError as error:
        print(f"INPUT is not valid JSON: {error}")
        return 2
    if not isinstance(values, dict):
        print('INPUT has to be an object, for example {"query": "remote work"}')
        return 2
    code = 2
    try:
        code = asyncio.run(
            _try(arguments.role, arguments.tool or None, values, arguments.search_database)
        )
    except* (MCPError, OSError):
        # The server has said why on its own.
        print("There is no session.")
    return code


if __name__ == "__main__":
    sys.exit(main())

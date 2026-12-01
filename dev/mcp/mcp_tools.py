
"""Lista o llama tools del servidor MCP configurado en .env."""

import asyncio
import json
import sys

from azure.identity import (
    DefaultAzureCredential,
    get_bearer_token_provider,
)
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from agent.infrastructure.config.settings import Settings


def argument(value: str):
    """Interpreta valores JSON y conserva como texto los demás."""

    try:
        return json.loads(value)

    except json.JSONDecodeError:
        return value


async def main(args: list[str]) -> int:

    settings = Settings()

    headers = {
        "X-Bank-Domain": settings.domain,
    }

    if settings.mcp.scope:

        token = get_bearer_token_provider(
            DefaultAzureCredential(),
            settings.mcp.scope,
        )()

        headers["Authorization"] = f"Bearer {token}"

    transport = StreamableHttpTransport(
        settings.mcp.url,
        headers=headers,
    )

    async with Client(transport) as client:

        if not args:

            tools = await client.list_tools()

            print(
                f"{settings.mcp.url} - "
                f"{settings.domain} - {len(tools)} tools"
            )

            for tool in sorted(
                tools,
                key=lambda tool: tool.name,
            ):

                kind = (
                    "consulta"
                    if tool.annotations
                    and tool.annotations.read_only_hint
                    else "acción sensible"
                )

                parameters = ", ".join(
                    tool.input_schema.get("properties", {})
                )

                print(
                    f"  {tool.name:30} {kind:16} "
                    f"({parameters})"
                )

            return 0

        name, pairs = args[0], dict(
            pair.split("=", 1)
            for pair in args[1:]
        )

        try:

            result = await client.call_tool(
                name,
                {
                    key: argument(value)
                    for key, value in pairs.items()
                },
            )

        except ToolError as error:

            print(f"  Error de la tool: {error}")

            return 1

        print(
            json.dumps(
                result.structured_content,
                ensure_ascii=False,
                indent=2,
            )
        )

        return 0


if __name__ == "__main__":

    sys.stdout.reconfigure(encoding="utf-8")

    sys.exit(asyncio.run(main(sys.argv[1:])))

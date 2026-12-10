"""McpTools contra el mock MCP en memoria: las mismas tools y errores que verá el agente, sin red."""

import asyncio
import json

import pytest
from mock_mcp import create_server

from agent.domain.errors import AgentError
from agent.domain.models import ToolCall, ToolStatus
from agent.infrastructure.mcp.mcp_tools import DOMAIN_HEADER, McpTools, mcp_client


@pytest.fixture
def mcp_tools(tmp_path):
    return McpTools(create_server(tmp_path / "bank.sqlite3"))


def test_definitions_mark_the_sensitive_actions(mcp_tools):
    definitions = {tool.name: tool for tool in mcp_tools.definitions()}

    assert definitions["request_fee_refund"].sensitive
    assert not definitions["get_charged_fees"].sensitive
    assert "customer_id" in definitions["get_charged_fees"].parameters["properties"]
    for name in ("get_transaction_details", "get_merchant_history"):
        assert not definitions[name].sensitive
        assert definitions[name].parameters["required"] == ["customer_id", "reference"]


def test_a_query_returns_the_structured_content(mcp_tools):
    call = ToolCall(id="c1", name="get_charged_fees", arguments={"customer_id": "CUS-1001"})
    result = mcp_tools.call(call)

    assert result.status == ToolStatus.OK
    assert [fee["id"] for fee in json.loads(result.content)["result"]] == ["FEE-4001", "FEE-4002"]


def test_transaction_detail_and_merchant_history_are_returned_as_structured_content(mcp_tools):
    arguments = {"customer_id": "CUS-1001", "reference": "OP-781245"}
    details = mcp_tools.call(ToolCall(id="c1", name="get_transaction_details", arguments=arguments))
    history = mcp_tools.call(ToolCall(id="c2", name="get_merchant_history", arguments=arguments))

    assert details.status == history.status == ToolStatus.OK
    assert json.loads(details.content)["service"] == "YouTube Premium"
    charges = json.loads(history.content)["result"]
    assert [(charge["date"], charge["amount"]) for charge in charges] == [
        (f"2026-{month:02d}-15", -24.90) for month in range(10, 4, -1)
    ]


def test_a_business_error_goes_back_to_the_model(mcp_tools):
    call = ToolCall(id="c1", name="get_cards", arguments={"customer_id": "CUS-9999"})
    result = mcp_tools.call(call)

    assert result.status == ToolStatus.ERROR
    assert "CUS-9999 no existe" in result.content


def test_an_unreachable_mcp_is_an_agent_error():
    with pytest.raises(AgentError, match="no se pudo llamar al MCP"):
        McpTools("http://127.0.0.1:9/mcp", "fees").definitions()


def test_the_agent_tells_the_mcp_its_domain():
    assert mcp_client("http://127.0.0.1:8200/mcp", "fees").transport.headers == {DOMAIN_HEADER: "fees"}


def test_with_a_token_the_agent_sends_it_as_bearer():
    client = mcp_client("https://mcp.example/mcp", "fees", token=lambda: "token-1")

    assert client.transport.headers == {DOMAIN_HEADER: "fees", "Authorization": "Bearer token-1"}


def test_it_also_works_inside_an_event_loop(mcp_tools):
    """uvicorn arma el agente dentro de su event loop: ahí asyncio.run() solo no funciona."""

    async def inside_uvicorn():
        return {tool.name for tool in mcp_tools.definitions()}

    assert {"get_transaction_details", "get_merchant_history"} <= asyncio.run(inside_uvicorn())

"""Contrato del mock MCP, filtro por dominio y errores de negocio."""

import asyncio
import json
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import uvicorn
import mock_mcp
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from mock_mcp import DOMAINS, create_server
from transaction_store import TransactionStore

from agent.infrastructure.persistence.sqlite_pending_actions import SqlitePendingActions

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "dev" / "mcp" / "contract.json"
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
SENSITIVE = {"request_fee_refund", "request_credit_line_increase", "block_card", "block_card_temp", "unblock_card_temp", "file_claim", "submit_loan_application",
             "update_contact_details"}


@pytest.fixture(autouse=True)
def isolate_transaction_db(monkeypatch, tmp_path):
    monkeypatch.setattr(mock_mcp, "TRANSACTIONS_DB", tmp_path / "bank.sqlite3")


def run(coroutine):
    return asyncio.run(coroutine)


async def call(name: str, arguments: dict):
    async with Client(create_server()) as client:
        return await client.call_tool(name, arguments)


def test_agent_can_migrate_movements_from_v1_without_reseeding(tmp_path):
    path = tmp_path / "v1.sqlite3"
    TransactionStore(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE pending_actions")
        db.execute("PRAGMA user_version = 1")
        db.execute("UPDATE transactions SET description = 'Descriptor editado' WHERE operation_number = 'OP-781245'")
        original = db.execute("SELECT * FROM transactions ORDER BY id").fetchall()

    SqlitePendingActions(path)
    assert TransactionStore(path).find("CUS-1001", "OP-781245").description == "Descriptor editado"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM pending_actions").fetchone() == (0,)
        assert db.execute("SELECT * FROM transactions ORDER BY id").fetchall() == original


def test_mcp_seeds_movements_when_agent_initialized_the_database_first(tmp_path):
    path = tmp_path / "bank.sqlite3"
    SqlitePendingActions(path)
    create_server(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM transactions").fetchone() == (157,)


def test_mock_matches_contract():

    async def tools():
        return sorted(await create_server().list_tools(), key=lambda tool: tool.name)

    mock = [
        {"name": t.name, "domains": sorted(t.tags), "description": t.description,
         "annotations": t.annotations.model_dump(exclude_none=True), "input_schema": t.parameters,
         "output_schema": t.output_schema}
        for t in run(tools())
    ]
    assert mock == CONTRACT


def test_sensitive_actions_are_marked_destructive():
    async def tools():
        return await create_server().list_tools()

    for tool in run(tools()):
        assert tool.annotations.destructive_hint is (tool.name in SENSITIVE), tool.name


def test_duplicated_charge_of_the_course_case():
    result = run(call("get_transactions", {"customer_id": "CUS-1001", "limit": 2}))
    first, second = result.structured_content["result"]
    assert first["amount"] == second["amount"] and first["description"] == second["description"]


def test_subscription_history_is_scoped_and_persists():
    arguments = {"customer_id": "CUS-1001", "reference": "OP-781245"}
    detail = run(call("get_transaction_details", arguments)).structured_content
    assert detail["statement_code"] == "GOOG*YT"
    assert detail["description"] == "GOOGLE *YouTubePremium"
    assert detail["service"] == "YouTube Premium"
    assert detail["merchant"] == "Google"
    assert detail["card_last4"] == "4417"
    history = run(call("get_merchant_history", arguments)).structured_content["result"]
    assert [charge["date"] for charge in history] == [f"2026-{month:02d}-15" for month in range(10, 4, -1)]
    assert {(charge["amount"], charge["currency"]) for charge in history} == {(-24.90, "PEN")}

    with closing(sqlite3.connect(mock_mcp.TRANSACTIONS_DB)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 157
        db.execute("UPDATE transactions SET description = ? WHERE operation_number = ?", ("Descriptor editado", "OP-781245"))
        db.execute("""INSERT INTO transactions
                      (id, customer_id, operation_number, date, amount_minor, currency, description, statement_code,
                       merchant, service, category, channel, card_id, card_last4)
                      SELECT 'TRX-9900', customer_id, 'OP-990001', '2026-11-15', amount_minor, currency, description,
                             statement_code, merchant, service, category, channel, card_id, card_last4
                      FROM transactions WHERE operation_number = 'OP-781245'""")

    latest = run(call("get_transactions", {"customer_id": "CUS-1001", "limit": 1})).structured_content["result"][0]
    assert latest["id"] == "TRX-9900"
    assert latest["description"] == "Descriptor editado"
    assert run(call("get_transaction_details", arguments)).structured_content["description"] == "Descriptor editado"

    with pytest.raises(ToolError, match="No se encontró el movimiento"):
        run(call("get_transaction_details", arguments | {"customer_id": "CUS-1002"}))
    with pytest.raises(ToolError, match="No se encontró el movimiento"):
        run(call("get_merchant_history", arguments | {"customer_id": "CUS-1002"}))
    claim = {"customer_id": "CUS-1001", "transaction_id": detail["id"], "reason": "No reconozco el consumo"}
    with pytest.raises(ToolError, match="no es del cliente"):
        run(call("file_claim", claim | {"customer_id": "CUS-1002"}))
    assert run(call("file_claim", claim)).structured_content["transaction_id"] == detail["id"]


def test_business_errors_are_readable():
    with pytest.raises(ToolError, match="El cliente CUS-9999 no existe"):
        run(call("get_cards", {"customer_id": "CUS-9999"}))
    with pytest.raises(ToolError, match="no admite devolución"):
        run(call("request_fee_refund", {"fee_id": "FEE-4001", "reason": "cobro indebido"}))


def test_block_card_twice_in_the_same_server():
    async def twice():
        async with Client(create_server()) as client:
            await client.call_tool("block_card", {"card_id": "CRD-2001", "reason": "robo"})
            await client.call_tool("block_card", {"card_id": "CRD-2001", "reason": "robo"})

    with pytest.raises(ToolError, match="ya está bloqueada"):
        run(twice())
    # un servidor nuevo arranca con los datos de siempre
    assert run(call("get_cards", {"customer_id": "CUS-1001"})).structured_content["result"][0]["status"] == "active"


def test_temporary_block_can_be_reversed():
    async def check():
        async with Client(create_server()) as client:
            blocked = await client.call_tool(
                "block_card_temp",
                {"card_id": "CRD-2001", "reason": "cargo no reconocido"},
            )
            assert blocked.structured_content["status"] == "temporarily_blocked"

            reactivated = await client.call_tool(
                "unblock_card_temp",
                {"card_id": "CRD-2001", "reason": "cargo reconocido"},
            )
            assert reactivated.structured_content["status"] == "active"

    run(check())


@pytest.mark.parametrize("tool_name", ["block_card_temp", "unblock_card_temp"])
def test_temporary_tools_preserve_permanent_block(tool_name):
    async def check():
        async with Client(create_server()) as client:
            await client.call_tool(
                "block_card", {"card_id": "CRD-2001", "reason": "robo"}
            )

            with pytest.raises(ToolError, match="bloqueada definitivamente"):
                await client.call_tool(
                    tool_name, {"card_id": "CRD-2001", "reason": "prueba"}
                )

            result = await client.call_tool("get_cards", {"customer_id": "CUS-1001"})
            card = next(
                card for card in result.structured_content["result"]
                if card["id"] == "CRD-2001"
            )
            assert card["status"] == "blocked"

    run(check())



def test_installment_is_calculated_not_estimated():
    result = run(call("simulate_installment", {"amount": 20000, "term_months": 24}))
    assert result.structured_content["monthly_installment"] == 985.64


def test_each_domain_sees_only_its_tools():
    """Por HTTP, como lo usa el agente: X-Bank-Domain filtra las tools."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def check():
        server = uvicorn.Server(uvicorn.Config(create_server().http_app(path="/mcp"), port=port, log_level="warning"))
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        try:
            url = f"http://127.0.0.1:{port}/mcp"
            async with Client(url) as client:
                assert {tool.name for tool in await client.list_tools()} == {tool["name"] for tool in CONTRACT}
            visible = {}
            for domain in DOMAINS:
                async with Client(StreamableHttpTransport(url, headers={"X-Bank-Domain": domain})) as client:
                    visible[domain] = {tool.name for tool in await client.list_tools()}
            async with Client(StreamableHttpTransport(url, headers={"X-Bank-Domain": "fees"})) as client:
                with pytest.raises(ToolError, match="Unknown tool"):
                    await client.call_tool("block_card", {"card_id": "CRD-2001", "reason": "robo"})
            return visible
        finally:
            server.should_exit = True
            await task

    visible = run(check())
    assert visible == {domain: {tool["name"] for tool in CONTRACT if domain in tool["domains"]} for domain in DOMAINS}

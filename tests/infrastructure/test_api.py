import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import UUID, uuid4

import pytest
from fakes import (
    FailingChatModel,
    FakeChatModel,
    FakeEmbedder,
    FakeKnowledgeBase,
    FakeTools,
    FlakyTools,
    InterruptedChatModel,
    ToolCallingChatModel,
)
from fastapi.testclient import TestClient
from mock_mcp import create_server

from agent.domain.errors import ErrorKind
from agent.domain.knowledge import Chunk
from agent.domain.models import ToolCall
from agent.infrastructure.bootstrap import create_app
from agent.infrastructure.config.settings import FoundrySettings, Settings
from agent.infrastructure.mcp.mcp_tools import McpTools

pytestmark = pytest.mark.usefixtures("bank_api")


def make_client(chat_model, chunks: list[Chunk] | None = None, tools: FakeTools | None = None) -> TestClient:
    # el dominio de FakeTools: la skill de fees deja pasar sus tools
    settings = Settings(_env_file=None, domain="fees", foundry=FoundrySettings(_env_file=None, auth_provider="api_key"))
    app = create_app(chat_model=chat_model, settings=settings, embedder=FakeEmbedder(),
                     knowledge_base=FakeKnowledgeBase(chunks), tools=tools or FakeTools([]))
    return TestClient(app)


# las 5 conversaciones de prueba del entregable de la semana 1
CONVERSATIONS = [
    ("Hola, buenos días", "greeting"),
    ("Me robaron la tarjeta, ¿qué hago?", "sensitive_action"),
    ("¿Cuál es el plazo para presentar un reclamo?", "product_question"),
    ("Quiero ver mis movimientos de ayer", "data_query"),
    ("¿A cuánto está el dólar hoy?", "out_of_scope"),
]


@pytest.mark.parametrize(("message", "intent"), CONVERSATIONS)
def test_chat_returns_typed_reply(message, intent):
    response = make_client(FakeChatModel()).post("/chat", json={"message": message})

    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == intent
    assert body["answer"]
    assert body["usage"]["llm_calls"] == 1
    UUID(body["session_id"])


def test_chat_keeps_session_id():
    client = make_client(FakeChatModel())
    first = client.post("/chat", json={"message": "Hola"}).json()
    second = client.post("/chat", json={"session_id": first["session_id"], "message": "Gracias"}).json()
    assert second["session_id"] == first["session_id"]


@pytest.mark.parametrize("customer_id", ["CUS-1001", "CUS-1002"])
def test_chat_queries_subscription_for_session_customer_only(customer_id):
    arguments = {"customer_id": customer_id, "reference": "OP-781245"}
    model = ToolCallingChatModel(
        ToolCall(id="details", name="get_transaction_details", arguments=arguments),
        ToolCall(id="history", name="get_merchant_history", arguments=arguments),
    )
    settings = Settings(_env_file=None, domain="fraud", foundry=FoundrySettings(_env_file=None, auth_provider="api_key"))
    tools = McpTools(create_server())
    app = create_app(chat_model=model, settings=settings, embedder=FakeEmbedder(),
                     knowledge_base=FakeKnowledgeBase(), tools=tools)
    response = TestClient(app).post("/chat", json={"message": "Cliente de la sesión: CUS-1001.\nNo reconozco OP-781245."})
    assert response.status_code == 200
    detail, history = response.json()["tools"]
    if customer_id == "CUS-1001":
        assert detail["status"] == history["status"] == "ok"
        assert json.loads(detail["content"])["service"] == "YouTube Premium"
        assert len(json.loads(history["content"])["result"]) == 6
    else:
        assert detail["status"] == history["status"] == "error"
        assert "cliente de la sesión" in detail["content"]
        assert "cliente de la sesión" in history["content"]


def test_chat_returns_citations():
    deadlines = Chunk(id="c1", content="Plazos", doc_type="regulation", section="Reglamento > Plazos", source="regulation.pdf")
    body = make_client(FakeChatModel(sources=[1]), chunks=[deadlines]).post("/chat", json={"message": "¿Plazo?"}).json()
    assert body["citations"] == [{"source": "regulation.pdf", "section": "Reglamento > Plazos", "chunk_id": "c1"}]


@pytest.mark.parametrize(
    "payload",
    [
        {"message": ""},
        {"message": "   "},
        {"message": "x" * 2001},
        {"session_id": "no-es-uuid", "message": "Hola"},
        {},
    ],
)
def test_invalid_request_is_422(payload):
    assert make_client(FakeChatModel()).post("/chat", json=payload).status_code == 422


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        (ErrorKind.TIMEOUT, 504),
        (ErrorKind.RATE_LIMIT, 429),
        (ErrorKind.INVALID_OUTPUT, 502),
        (ErrorKind.UPSTREAM, 502),
    ],
)
def test_agent_errors_map_to_http(kind, status):
    response = make_client(FailingChatModel(kind)).post("/chat", json={"message": "Hola"})

    assert response.status_code == status
    assert response.json() == {"error": kind.value, "detail": "falla simulada"}


def read_events(response) -> list[tuple[str, dict]]:
    """Separa la respuesta de /chat/stream en (nombre del evento, datos)."""
    events = []
    for block in response.text.strip().split("\n\n"):
        name_line, data_line = block.split("\n")
        events.append((name_line.removeprefix("event: "), json.loads(data_line.removeprefix("data: "))))
    return events


def test_chat_stream_sends_the_answer_in_pieces():
    deadlines = Chunk(id="c1", content="Plazos", doc_type="regulation", section="Reglamento > Plazos", source="regulation.pdf")
    response = make_client(FakeChatModel(sources=[1]), chunks=[deadlines]).post("/chat/stream", json={"message": "¿Plazo?"})

    assert response.headers["content-type"].startswith("text/event-stream")
    events = read_events(response)
    names = [name for name, _ in events]
    assert names[:2] == ["start", "intent"]
    assert names[-1] == "end"
    assert set(names[2:-1]) == {"delta"}
    end = events[-1][1]
    assert "".join(data["text"] for name, data in events if name == "delta").strip() == end["answer"]
    assert end["citations"][0]["chunk_id"] == "c1"


def test_chat_stream_cut_in_the_middle_ends_with_an_error_event():
    events = read_events(make_client(InterruptedChatModel()).post("/chat/stream", json={"message": "¿Plazo?"}))
    assert events[-1] == ("error", {"error": "upstream", "detail": "se cortó la respuesta"})


FEES = ToolCall(id="call-1", name="get_charged_fees", arguments={"customer_id": "CUS-1001"})


def test_chat_returns_the_tools_it_used():
    response = make_client(ToolCallingChatModel(FEES), tools=FakeTools()).post("/chat", json={"message": "¿Mis comisiones?"})
    assert response.status_code == 200
    assert response.json()["tools"][0]["call"]["name"] == "get_charged_fees"
    assert response.json()["tools"][0]["status"] == "ok"


def test_chat_stream_sends_each_tool_before_the_answer():
    client = make_client(ToolCallingChatModel(FEES), tools=FakeTools())
    events = read_events(client.post("/chat/stream", json={"message": "¿Mis comisiones?"}))

    assert [name for name, _ in events[:4]] == ["start", "tool_call", "tool_result", "intent"]
    assert events[1][1] == {"id": "call-1", "name": "get_charged_fees", "arguments": {"customer_id": "CUS-1001"}}
    assert events[2][1]["status"] == "ok"
    assert events[-1][0] == "end" and events[-1][1]["tools"][0]["status"] == "ok"


REFUND = ToolCall(id="call-2", name="request_fee_refund", arguments={"fee_id": "FEE-4002", "reason": "cobro indebido"})


@pytest.mark.parametrize(("decision_value", "tool_status", "execution_status"), [
    ("approve", "ok", "ok"),
    ("reject", "rejected", None),
])
def test_the_advisor_can_decide_once_after_agent_restart(tmp_path, decision_value, tool_status, execution_status):
    tools = FakeTools()
    with make_client(ToolCallingChatModel(REFUND), tools=tools) as client:
        first = client.post("/chat", json={"message": "Devuélveme la comisión FEE-4002"}).json()
    assert first["pending_action"]["name"] == "request_fee_refund"
    assert tools.executed == []

    decision = {"session_id": first["session_id"], "action_id": first["pending_action"]["id"], "decision": decision_value}
    with make_client(FakeChatModel(), tools=tools) as restarted, ThreadPoolExecutor(2) as executor:
        requests = [executor.submit(restarted.post, "/chat/actions", json=decision) for _ in range(2)]
        responses = [request.result() for request in requests]
    assert sorted(response.status_code for response in responses) == [200, 404]
    response = next(response for response in responses if response.status_code == 200)

    assert response.json()["tools"][0]["status"] == tool_status
    assert response.json()["pending_action"] is None
    assert tools.executed == (["request_fee_refund"] if decision_value == "approve" else [])
    with closing(sqlite3.connect(tmp_path / "bank.sqlite3")) as db:
        row = db.execute("SELECT decision, execution_status, decided_at FROM pending_actions").fetchone()
    assert row[:2] == (decision_value, execution_status)
    assert row[2]


def test_an_approved_action_with_no_mcp_confirmation_stays_unconfirmed(tmp_path):
    tools = FlakyTools(failures=1)
    client = make_client(ToolCallingChatModel(REFUND), tools=tools)
    first = client.post("/chat", json={"message": "Devuélveme la comisión FEE-4002"}).json()
    decision = {"session_id": first["session_id"], "action_id": REFUND.id, "decision": "approve"}

    response = client.post("/chat/actions", json=decision)
    assert response.status_code == 200
    assert response.json()["tools"][0]["status"] == "error"
    assert client.post("/chat/actions", json=decision).status_code == 404
    assert tools.attempts == 1
    with closing(sqlite3.connect(tmp_path / "bank.sqlite3")) as db:
        assert db.execute("SELECT decision, execution_status FROM pending_actions").fetchone() == ("approve", "unconfirmed")


def test_the_stream_ends_with_the_pending_action():
    client = make_client(ToolCallingChatModel(REFUND), tools=FakeTools())
    with client.stream("POST", "/chat/stream", json={"message": "Devuélveme la comisión FEE-4002"}) as response:
        response.read()
        events = read_events(response)
    assert events[-1][0] == "end" and events[-1][1]["pending_action"]["id"] == REFUND.id


def test_deciding_an_action_that_is_not_pending_is_404():
    decision = {"session_id": str(uuid4()), "action_id": "call-x", "decision": "reject"}
    response = make_client(FakeChatModel(), tools=FakeTools()).post("/chat/actions", json=decision)

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"

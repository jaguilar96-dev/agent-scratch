import json
import logging
from collections.abc import Iterator
from secrets import compare_digest
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from agent.application.chat_service import AdvisorRequest, ChatService, CustomerContext
from agent.domain.errors import AgentError, ErrorKind
from agent.domain.models import AgentTurn, AnswerDelta, IntentDetected, ToolCall, ToolResult, TurnEvent
from agent.infrastructure.api.schemas import (
    ActionDecision,
    AdvisorDetail,
    AdvisorItem,
    AdvisorPage,
    AdvisorState,
    ChatRequest,
    ChatResponse,
    ConversationHistory,
    ConversationMetadata,
    ErrorResponse,
    VisibleMessage,
    VisibleText,
)
from agent.infrastructure.bank.demo_cards import CARDS

log = logging.getLogger(__name__)

ERROR_STATUS = {
    ErrorKind.TIMEOUT: 504,
    ErrorKind.RATE_LIMIT: 429,
    ErrorKind.INVALID_OUTPUT: 502,
    ErrorKind.UPSTREAM: 502,
    ErrorKind.NOT_FOUND: 404,
    ErrorKind.CONFLICT: 409,
}
ERROR_RESPONSES = {status: {"model": ErrorResponse} for status in set(ERROR_STATUS.values())}
CustomerHeader = Annotated[str | None, Header(alias="X-Cliente-Id", pattern=r"^CUS-[0-9]{4}$")]
PortalToken = Annotated[str | None, Header(alias="X-IO-Clientes-Token")]
AdvisorToken = Annotated[str | None, Header(alias="X-Agent-Advisor-Token")]


async def agent_error_handler(request: Request, error: AgentError) -> JSONResponse:
    log.warning("%s %s falló: %s", request.method, request.url.path, error, exc_info=error.__cause__)
    body = ErrorResponse(error=error.kind, detail=error.detail)
    return JSONResponse(status_code=ERROR_STATUS[error.kind], content=body.model_dump(mode="json"))


def build_router(chat_service: ChatService, *, portal_token: str = "", advisor_token: str = "") -> APIRouter:
    if portal_token and portal_token == advisor_token:
        raise ValueError("IO_CLIENTES_TOKEN y AGENT_ADVISOR_TOKEN deben ser distintos.")
    router = APIRouter()

    def optional_customer(customer_id: CustomerHeader = None, token: PortalToken = None) -> CustomerContext | None:
        if customer_id is None and token is None:
            return None
        if not _valid_token(token, portal_token):
            raise HTTPException(401, "Se requiere la identidad de servicio de io-clientes.")
        if customer_id is None:
            raise HTTPException(422, "Se requiere X-Cliente-Id.")
        return CustomerContext(customer_id, tuple(card.id for card in CARDS if card.customer_id == customer_id))

    def authorize_portal(
        cliente_id: str, customer: Annotated[CustomerContext | None, Depends(optional_customer)],
    ) -> None:
        if customer is None:
            raise HTTPException(401, "Se requiere la identidad de servicio de io-clientes.")
        if customer.id != cliente_id:
            raise AgentError(ErrorKind.NOT_FOUND, "No se encontró la conversación.")

    def authorize_advisor(token: AdvisorToken = None) -> None:
        if not _valid_token(token, advisor_token):
            raise HTTPException(401, "Se requiere la identidad de servicio del asesor.")

    def chat_session(chat_request: ChatRequest, customer: CustomerContext | None) -> UUID:
        if customer is not None and chat_request.session_id is None:
            raise HTTPException(422, "Se requiere session_id para el chat del portal.")
        if chat_request.session_id is not None:
            if customer is None and chat_service.conversation_customer(str(chat_request.session_id)) is not None:
                raise AgentError(ErrorKind.NOT_FOUND, "No se encontró la conversación.")
            return chat_request.session_id
        return uuid4()

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/clientes/{cliente_id}/conversaciones", dependencies=[Depends(authorize_portal)])
    def list_conversations(cliente_id: str) -> list[ConversationMetadata]:
        return [ConversationMetadata.model_validate(row) for row in chat_service.list_conversations(cliente_id)]

    @router.post("/clientes/{cliente_id}/conversaciones", status_code=201, dependencies=[Depends(authorize_portal)])
    def create_conversation(cliente_id: str) -> ConversationMetadata:
        return ConversationMetadata.model_validate(chat_service.create_conversation(cliente_id))

    @router.get(
        "/clientes/{cliente_id}/conversaciones/{id}",
        dependencies=[Depends(authorize_portal)],
        response_model_exclude_none=True,
    )
    def open_conversation(cliente_id: str, id: UUID) -> ConversationHistory:
        conversation = chat_service.open_conversation(cliente_id, str(id))
        messages = [
            VisibleMessage.model_validate(entry) for entry in conversation.messages if entry["role"] in {"user", "assistant"}
        ]
        return ConversationHistory(
            id=UUID(conversation.summary.id), title=conversation.summary.title,
            updated_at=conversation.summary.updated_at, messages=messages,
        )

    @router.get("/asesor/solicitudes", dependencies=[Depends(authorize_advisor)], responses=ERROR_RESPONSES)
    def list_advisor_requests(
        estado: AdvisorState = "pendiente", limit: Annotated[int, Query(ge=1)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> AdvisorPage:
        items, next_offset = chat_service.list_advisor_requests(attended=estado == "atendida", limit=limit, offset=offset)
        return AdvisorPage(items=[_advisor_item(item) for item in items], next_offset=next_offset)

    @router.get(
        "/asesor/solicitudes/{session_id}/{action_id}", dependencies=[Depends(authorize_advisor)], responses=ERROR_RESPONSES,
    )
    def advisor_request(session_id: UUID, action_id: str) -> AdvisorDetail:
        request = chat_service.advisor_request(str(session_id), action_id)
        card_id = request.record.call.arguments.get("card_id")
        card_last4 = next((card.last4 for card in CARDS if card.id == card_id and card.customer_id == request.customer_id), None)
        return AdvisorDetail(
            **_advisor_item(request).model_dump(),
            messages=[VisibleText.model_validate(entry) for entry in request.messages if entry["role"] in {"user", "assistant"}],
            card_last4=card_last4, decided_at=request.record.decided_at,
            advisor=request.record.advisor, reason=request.record.reason,
        )

    @router.post("/chat", responses=ERROR_RESPONSES)
    def chat(
        chat_request: ChatRequest, customer: Annotated[CustomerContext | None, Depends(optional_customer)],
    ) -> ChatResponse:
        session_id = chat_session(chat_request, customer)
        turn = chat_service.handle(str(session_id), chat_request.message, customer=customer)
        return _chat_response(session_id, turn, portal=customer is not None)

    @router.post("/chat/stream", responses=ERROR_RESPONSES, response_class=StreamingResponse)
    def chat_stream(
        chat_request: ChatRequest, customer: Annotated[CustomerContext | None, Depends(optional_customer)],
    ) -> StreamingResponse:
        """La misma conversación que /chat, en Server-Sent Events: start, tool_call y tool_result por cada tool, intent,
        delta…, y al final end o error."""
        session_id = chat_session(chat_request, customer)
        # reescribir y buscar ocurren en esta línea: si fallan, la API responde con su código HTTP como en /chat
        events = chat_service.handle_stream(str(session_id), chat_request.message, customer=customer)
        return StreamingResponse(
            _server_sent_events(session_id, events, portal=customer is not None), media_type="text/event-stream",
        )

    @router.post("/chat/actions", responses=ERROR_RESPONSES)
    def decide(action: ActionDecision, token: AdvisorToken = None) -> ChatResponse:
        """S8: el asesor aprueba o rechaza la acción sensible pendiente. 404 si la sesión no tiene una con ese id."""
        if advisor_token or portal_token:
            authorize_advisor(token)
        customer_id = chat_service.conversation_customer(str(action.session_id))
        if customer_id is not None and not advisor_token:
            authorize_advisor(token)
        turn = chat_service.resolve(
            str(action.session_id), action.action_id, action.decision, customer_id=customer_id,
            advisor=action.advisor, reason=action.reason,
        )
        return _chat_response(action.session_id, turn)

    return router


def _valid_token(provided: str | None, configured: str) -> bool:
    return bool(configured and provided and compare_digest(provided.encode(), configured.encode()))


def _advisor_item(request: AdvisorRequest) -> AdvisorItem:
    record = request.record
    return AdvisorItem(
        session_id=UUID(record.session_id), action_id=record.call.id, customer_id=request.customer_id,
        action_type=record.call.name, created_at=record.created_at, state="atendida" if record.decision else "pendiente",
        decision=record.decision, execution_state=request.execution_state,
    )


def _chat_response(session_id: UUID, turn: AgentTurn, *, portal: bool = False) -> ChatResponse:
    return ChatResponse(
        session_id=session_id,
        intent=turn.reply.intent,
        answer=turn.reply.answer,
        usage=turn.usage,
        citations=turn.citations,
        tools=[] if portal else turn.tools,
        pending_action=None if portal else turn.pending_action,
        blocked=turn.blocked,
    )


def _server_sent_events(session_id: UUID, events: Iterator[TurnEvent], *, portal: bool = False) -> Iterator[str]:
    yield _event("start", {"session_id": str(session_id)})
    try:
        for event in events:
            match event:
                case ToolCall() if not portal:
                    yield _event("tool_call", event.model_dump(mode="json"))
                case ToolResult(call=call) if not portal:
                    yield _event("tool_result", {"id": call.id, "name": call.name, "status": event.status, "content": event.content})
                case IntentDetected(intent=intent):
                    yield _event("intent", {"intent": intent})
                case AnswerDelta(text=text):
                    yield _event("delta", {"text": text})
                case AgentTurn():
                    yield _event("end", _chat_response(session_id, event, portal=portal).model_dump(mode="json"))
    except AgentError as error:
        # el 200 ya se envió: la falla viaja como un evento más, y el turno no quedó guardado
        log.warning("POST /chat/stream se cortó: %s", error, exc_info=error.__cause__)
        yield _event("error", ErrorResponse(error=error.kind, detail=error.detail).model_dump(mode="json"))


def _event(name: str, data: dict) -> str:
    # formato Server-Sent Events: una línea "event:", una "data:" con JSON y una línea en blanco que lo cierra
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

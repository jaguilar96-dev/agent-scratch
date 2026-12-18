"""API interna del Banco Demo sobre SQLite."""

import logging
import sqlite3
from secrets import compare_digest
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agent.domain.models import ActionOutcome, Decision, PendingActionRecord, ToolCall, ToolResult, ToolStatus
from agent.infrastructure.bank.models import MerchantCharge, Transaction, TransactionDetails
from agent.infrastructure.config.settings import BankSettings

from .database import initialize_database
from .pending_action_store import PendingActionStore
from .transaction_store import TransactionStore

log = logging.getLogger(__name__)
CustomerId = Annotated[str, Path(pattern=r"^CUS-\d{4}$")]
Limit = Annotated[int, Query(ge=1, le=50)]


class ActionDecision(BaseModel):
    action_id: str
    decision: Decision
    advisor: str | None = None
    reason: str | None = None


class ActionResult(ToolResult):
    status: Literal[ToolStatus.OK, ToolStatus.ERROR]
    confirmed: bool = True


def create_app(settings: BankSettings | None = None) -> FastAPI:
    settings = settings or BankSettings()
    initialize_database(settings.db_path)
    transactions = TransactionStore(settings.db_path)
    pending_actions = PendingActionStore(settings.db_path)
    token = settings.api_token.get_secret_value()

    def authorize(authorization: Annotated[str, Header()] = "") -> None:
        if token and not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(status_code=401, detail="Se requiere el token de la API del banco.")

    app = FastAPI(title="Banco Demo")
    router = APIRouter(dependencies=[Depends(authorize)])

    @app.exception_handler(sqlite3.Error)
    async def database_error(request: Request, error: sqlite3.Error) -> JSONResponse:
        log.error("Falló la base SQLite en %s", request.method, exc_info=error)
        return JSONResponse(status_code=503, content={"detail": "La base del banco no está disponible."})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/customers/{customer_id}/transactions")
    def recent(customer_id: CustomerId, limit: Limit = 10) -> list[Transaction]:
        return transactions.recent(customer_id, limit)

    @router.get("/customers/{customer_id}/transactions/detail")
    def detail(customer_id: CustomerId, reference: str) -> TransactionDetails:
        movement = transactions.find(customer_id, reference)
        if movement is None:
            raise HTTPException(404, f"No se encontró el movimiento {reference} para el cliente {customer_id}")
        return movement

    @router.get("/customers/{customer_id}/transactions/merchant-history")
    def merchant_history(customer_id: CustomerId, reference: str, limit: Limit = 12) -> list[MerchantCharge]:
        return transactions.merchant_history(customer_id, detail(customer_id, reference), limit)

    @router.get("/sessions/{session_id}/pending-actions")
    def pending(session_id: str) -> ToolCall | None:
        return pending_actions.pending(session_id)

    @router.get("/pending-actions")
    def list_actions(
        attended: bool, limit: Annotated[int, Query(ge=1, le=100)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[PendingActionRecord]:
        return pending_actions.list_actions(attended=attended, limit=limit, offset=offset)

    @router.get("/sessions/{session_id}/pending-actions/detail")
    def get_action(session_id: str, action_id: str) -> PendingActionRecord | None:
        return pending_actions.get(session_id, action_id)

    @router.post("/sessions/{session_id}/pending-actions")
    def save(session_id: str, call: ToolCall, customer_id: str | None = None) -> bool:
        return pending_actions.save(session_id, call, customer_id=customer_id)

    @router.post("/sessions/{session_id}/pending-actions/decision")
    def decide(session_id: str, action: ActionDecision) -> ToolCall | None:
        return pending_actions.decide(
            session_id, action.action_id, action.decision, advisor=action.advisor, reason=action.reason,
        )

    @router.get("/sessions/{session_id}/pending-actions/decision")
    def outcome(session_id: str, action_id: str) -> ActionOutcome | None:
        return pending_actions.outcome(session_id, action_id)

    @router.post("/sessions/{session_id}/pending-actions/result", status_code=204)
    def record_result(session_id: str, result: ActionResult) -> Response:
        pending_actions.record_result(session_id, result, confirmed=result.confirmed)
        return Response(status_code=204)

    app.include_router(router)
    return app

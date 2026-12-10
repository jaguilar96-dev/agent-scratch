"""Contrato HTTP del agente. Solo crece con campos opcionales: T2 citations, T3 tools y pending_action, T4 trace_id."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent.domain.errors import ErrorKind
from agent.domain.guardrail import GuardLayer
from agent.domain.knowledge import Citation
from agent.domain.models import Decision, ExecutionState, Intent, ToolCall, ToolResult, Usage

UserMessage = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class ChatRequest(BaseModel):
    session_id: UUID | None = None
    message: UserMessage


class ConversationMetadata(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    updated_at: datetime = Field(serialization_alias="updatedAt")


class VisibleText(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class VisibleMessage(VisibleText):
    citations: list[Citation] | None = None


class ConversationHistory(ConversationMetadata):
    messages: list[VisibleMessage]


class ChatResponse(BaseModel):
    session_id: UUID
    intent: Intent
    answer: str
    usage: Usage
    citations: list[Citation] = []
    tools: list[ToolResult] = []  # las tools que usó el agente en el turno, con su resultado
    pending_action: ToolCall | None = None  # S8: la acción sensible que espera la decisión del asesor
    blocked: GuardLayer | None = None  # S12: el guardrail que bloqueó el turno (input u output)


class ActionDecision(BaseModel):
    """S8: lo que decide el asesor sobre la acción pendiente de una sesión. action_id es el id de pending_action."""

    session_id: UUID
    action_id: str
    decision: Decision
    advisor: str | None = None
    reason: str | None = None


AdvisorState = Literal["pendiente", "atendida"]


class AdvisorItem(BaseModel):
    session_id: UUID
    action_id: str
    customer_id: str
    action_type: str
    created_at: datetime
    state: AdvisorState
    decision: Decision | None
    execution_state: ExecutionState | None


class AdvisorPage(BaseModel):
    items: list[AdvisorItem]
    next_offset: int | None


class AdvisorDetail(AdvisorItem):
    messages: list[VisibleText]
    card_last4: str | None
    decided_at: datetime | None
    advisor: str | None
    reason: str | None


class ErrorResponse(BaseModel):
    error: ErrorKind
    detail: str

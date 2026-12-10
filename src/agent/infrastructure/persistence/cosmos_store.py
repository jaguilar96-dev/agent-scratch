from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from azure.core import MatchConditions
from azure.cosmos import ContainerProxy
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosHttpResponseError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

from agent.domain.errors import AgentError, ErrorKind
from agent.domain.models import NEW_CONVERSATION_TITLE, Conversation, ConversationSummary, Message, decision_already_recorded

MAX_WRITE_ATTEMPTS = 8
COSMOS_PROPERTIES = {"_rid", "_self", "_etag", "_attachments", "_ts"}


class CosmosConversationStore:
    """Un documento por conversación, en la partición /userId del cliente o de la sesión de consola."""

    def __init__(self, container: ContainerProxy) -> None:
        self.container = container

    def create(self, customer_id: str, session_id: str) -> ConversationSummary:
        document = _new_document(customer_id, session_id)
        with _cosmos_errors():
            try:
                self.container.create_item(body=document)
            except CosmosResourceExistsError as error:
                raise AgentError(ErrorKind.CONFLICT, "La conversación ya existe.") from error
        return _summary(document)

    def list_for_customer(self, customer_id: str) -> list[ConversationSummary]:
        with _cosmos_errors():
            rows = self.container.query_items(
                query="SELECT c.id, c.title, c.updatedAt FROM c WHERE c.userId = @customerId ORDER BY c.updatedAt DESC",
                parameters=[{"name": "@customerId", "value": customer_id}],
                partition_key=customer_id,
            )
            return [_summary(row) for row in rows]

    def open(self, customer_id: str, session_id: str) -> Conversation:
        document = self._read(customer_id, session_id)
        if document is None:
            raise AgentError(ErrorKind.NOT_FOUND, "No se encontró la conversación.")
        return Conversation(_summary(document), document["messages"])

    def find_customer(self, session_id: str) -> str | None:
        with _cosmos_errors():
            rows = self.container.query_items(
                query="SELECT TOP 2 VALUE c.userId FROM c WHERE c.id = @id AND c.userId != @id",
                parameters=[{"name": "@id", "value": session_id}],
                enable_cross_partition_query=True,
            )
            owners = list(rows)
        if len(owners) > 1:
            raise AgentError(ErrorKind.NOT_FOUND, "No se encontró un propietario único para la conversación.")
        return owners[0] if owners else None

    def get(self, session_id: str) -> list[Message]:
        document = self._read(session_id, session_id)
        return document["messages"] if document is not None else []

    def append(self, session_id: str, message: Message) -> None:
        self.append_turn(session_id, [message])

    def append_turn(
        self, session_id: str, messages: list[Message], *, customer_id: str | None = None, title: str | None = None,
    ) -> None:
        owner = customer_id or session_id
        with _cosmos_errors():
            for _ in range(MAX_WRITE_ATTEMPTS):
                stored = self._read(owner, session_id)
                if stored is None and customer_id is not None:
                    raise AgentError(ErrorKind.NOT_FOUND, "No se encontró la conversación.")
                document = _new_document(owner, session_id) if stored is None else {
                    key: value for key, value in stored.items() if key not in COSMOS_PROPERTIES
                }
                if decision_already_recorded(document["messages"], messages):
                    return
                if title and document["title"] == NEW_CONVERSATION_TITLE:
                    document["title"] = title
                document["updatedAt"] = datetime.now(UTC).isoformat()
                document["messages"] = [*document["messages"], *messages]
                try:
                    if stored is None:
                        self.container.create_item(body=document)
                    else:
                        self.container.replace_item(
                            item=session_id, body=document, etag=stored["_etag"],
                            match_condition=MatchConditions.IfNotModified,
                        )
                    return
                except (CosmosAccessConditionFailedError, CosmosResourceExistsError):
                    continue
        raise AgentError(ErrorKind.CONFLICT, "La conversación cambió durante la escritura. Intenta de nuevo.")

    def _read(self, owner: str, session_id: str) -> dict[str, Any] | None:
        with _cosmos_errors():
            try:
                return self.container.read_item(item=session_id, partition_key=owner)
            except CosmosResourceNotFoundError:
                return None


def _new_document(owner: str, session_id: str) -> dict[str, Any]:
    return {
        "id": session_id, "userId": owner, "title": NEW_CONVERSATION_TITLE,
        "updatedAt": datetime.now(UTC).isoformat(), "messages": [],
    }


def _summary(document: dict[str, Any]) -> ConversationSummary:
    return ConversationSummary(document["id"], document["title"], datetime.fromisoformat(document["updatedAt"]))


@contextmanager
def _cosmos_errors() -> Iterator[None]:
    try:
        yield
    except CosmosHttpResponseError as error:
        raise AgentError(ErrorKind.UPSTREAM, f"error de Cosmos DB: HTTP {error.status_code}") from error

from copy import deepcopy
from datetime import UTC, datetime
from threading import Lock

from agent.domain.errors import AgentError, ErrorKind
from agent.domain.models import NEW_CONVERSATION_TITLE, Conversation, ConversationSummary, Message, decision_already_recorded


class InMemoryConversationStore:
    """Implementa el puerto ConversationStore en memoria."""

    def __init__(self) -> None:
        self._conversations: dict[tuple[str, str], Conversation] = {}
        self._lock = Lock()

    def create(self, customer_id: str, session_id: str) -> ConversationSummary:
        summary = ConversationSummary(session_id, NEW_CONVERSATION_TITLE, datetime.now(UTC))
        with self._lock:
            key = (customer_id, session_id)
            if key in self._conversations:
                raise AgentError(ErrorKind.CONFLICT, "La conversación ya existe.")
            self._conversations[key] = Conversation(summary, [])
        return summary

    def list_for_customer(self, customer_id: str) -> list[ConversationSummary]:
        with self._lock:
            summaries = [
                conversation.summary
                for (owner, _), conversation in self._conversations.items()
                if owner == customer_id
            ]
        return sorted(summaries, key=lambda summary: summary.updated_at, reverse=True)

    def open(self, customer_id: str, session_id: str) -> Conversation:
        with self._lock:
            conversation = self._conversations.get((customer_id, session_id))
            if conversation is None:
                raise AgentError(ErrorKind.NOT_FOUND, "No se encontró la conversación.")
            return deepcopy(conversation)

    def find_customer(self, session_id: str) -> str | None:
        with self._lock:
            owners = [owner for owner, id_ in self._conversations if id_ == session_id and owner != id_]
        if len(owners) > 1:
            raise AgentError(ErrorKind.NOT_FOUND, "No se encontró un propietario único para la conversación.")
        return owners[0] if owners else None

    def get(self, session_id: str) -> list[Message]:
        with self._lock:
            conversation = self._conversations.get((session_id, session_id))
            return deepcopy(conversation.messages) if conversation else []

    def append(self, session_id: str, message: Message) -> None:
        self.append_turn(session_id, [message])

    def append_turn(
        self, session_id: str, messages: list[Message], *, customer_id: str | None = None, title: str | None = None,
    ) -> None:
        key = (customer_id or session_id, session_id)
        with self._lock:
            current = self._conversations.get(key)
            if current is None and customer_id is not None:
                raise AgentError(ErrorKind.NOT_FOUND, "No se encontró la conversación.")
            history = current.messages if current else []
            if decision_already_recorded(history, messages):
                return
            previous_title = current.summary.title if current else NEW_CONVERSATION_TITLE
            next_title = title if title and previous_title == NEW_CONVERSATION_TITLE else previous_title
            summary = ConversationSummary(session_id, next_title, datetime.now(UTC))
            self._conversations[key] = Conversation(summary, [*history, *deepcopy(messages)])

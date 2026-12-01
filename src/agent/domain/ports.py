
"""Puertos: lo que el dominio necesita del mundo exterior."""

from collections.abc import Iterator
from typing import Protocol

from agent.domain.evaluation import Verdict
from agent.domain.knowledge import Chunk, Citation, SearchHit
from agent.domain.models import Message, ModelEvent, ModelResult, RewriteResult


class ChatModel(Protocol):
    """Modelo de lenguaje."""

    def complete(self, messages: list[Message]) -> ModelResult: ...

    def stream(self, messages: list[Message]) -> Iterator[ModelEvent]:
        """Igual que complete, pero entrega la respuesta mientras se escribe."""
        ...


class QueryRewriter(Protocol):
    """Reescribe una pregunta de seguimiento para que se entienda sin el historial."""

    def rewrite(self, messages: list[Message]) -> RewriteResult: ...


class ConversationStore(Protocol):
    """Historial por sesión."""

    def get(self, session_id: str) -> list[Message]: ...

    def append(self, session_id: str, message: Message) -> None: ...


class Embedder(Protocol):
    """Texto a vector."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class KnowledgeBase(Protocol):
    """Índice de conocimiento: Qdrant o Azure AI Search."""

    def publish(self, chunks: list[Chunk]) -> None:
        """Reemplaza todos los chunks de cada fuente publicada."""
        ...

    def count(self) -> int: ...

    def search(
        self, text: str, vector: list[float], top_k: int
    ) -> list[SearchHit]:
        """Los top_k chunks vigentes más relevantes para la pregunta."""
        ...


class Judge(Protocol):
    """Califica una respuesta contra los fragmentos que vio el modelo."""

    def evaluate(
        self,
        question: str,
        fragments: list[SearchHit],
        answer: str,
        cited: list[Citation],
    ) -> Verdict: ...

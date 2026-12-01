
from collections.abc import Iterator
from dataclasses import dataclass

from agent.domain.knowledge import Citation, SearchHit
from agent.domain.models import (
    AgentTurn,
    Message,
    ModelResult,
    TurnEvent,
    Usage,
)
from agent.domain.ports import (
    ChatModel,
    ConversationStore,
    Embedder,
    KnowledgeBase,
    QueryRewriter,
)


REWRITE_PROMPT = (
    "Reescribe la última pregunta del cliente para que se entienda sola, "
    "sin leer la conversación. "
    "Conserva los productos, montos y fechas que se mencionaron antes. "
    "No la respondas."
)

CONTEXT_HEADER = (
    "Fragmentos del corpus para la última pregunta. "
    "Si es product_question, responde solo con ellos y pon en "
    "el campo sources los números que usaste; "
    "si no tienen la respuesta, dilo. "
    "No escribas los números dentro de la respuesta."
)


@dataclass(frozen=True)
class PreparedTurn:
    """Lo que se arma antes de llamar al modelo:
    la pregunta, los mensajes con el contexto y lo que se encontró."""

    user: Message
    messages: list[Message]
    hits: list[SearchHit]
    rewrite_usage: Usage


class ChatService:
    """Caso de uso: resolver un turno de conversación con RAG.
    Solo conoce puertos, nunca infraestructura."""

    def __init__(
        self,
        model: ChatModel,
        rewriter: QueryRewriter,
        embedder: Embedder,
        knowledge_base: KnowledgeBase,
        store: ConversationStore,
        system_prompt: str,
        max_turns: int,
        top_k: int,
    ) -> None:
        self.model = model
        self.rewriter = rewriter
        self.embedder = embedder
        self.knowledge_base = knowledge_base
        self.store = store
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.top_k = top_k

    def handle(
        self,
        session_id: str,
        message: str,
    ) -> AgentTurn:
        prepared = self._prepare(session_id, message)

        return self._finish(
            session_id,
            prepared,
            self.model.complete(prepared.messages),
        )

    def handle_stream(
        self,
        session_id: str,
        message: str,
    ) -> Iterator[TurnEvent]:
        """Igual que handle, pero entrega la respuesta mientras el modelo la escribe.

        Reescribir y buscar ocurren antes de devolver los eventos:
        si fallan, la API todavía puede responder con su código HTTP.
        """

        prepared = self._prepare(session_id, message)

        return self._stream_answer(session_id, prepared)

    def _prepare(
        self,
        session_id: str,
        message: str,
    ) -> PreparedTurn:

        user: Message = {
            "role": "user",
            "content": message,
        }

        recent = self.store.get(session_id)[
            -self.max_turns * 2:
        ]

        query, rewrite_usage = message, Usage()

        # La primera pregunta ya se entiende sola.
        if recent:
            rewritten = self.rewriter.rewrite(
                [
                    {
                        "role": "system",
                        "content": REWRITE_PROMPT,
                    },
                    *recent,
                    user,
                ]
            )

            query = rewritten.query
            rewrite_usage = rewritten.usage

        hits = self.knowledge_base.search(
            query,
            self.embedder.embed([query])[0],
            self.top_k,
        )

        context: Message = {
            "role": "system",
            "content": _context_message(hits),
        }

        messages = [
            {
                "role": "system",
                "content": self.system_prompt,
            },
            *recent,
            context,
            user,
        ]

        return PreparedTurn(
            user=user,
            messages=messages,
            hits=hits,
            rewrite_usage=rewrite_usage,
        )

    def _stream_answer(
        self,
        session_id: str,
        prepared: PreparedTurn,
    ) -> Iterator[TurnEvent]:

        for event in self.model.stream(prepared.messages):
            yield (
                self._finish(session_id, prepared, event)
                if isinstance(event, ModelResult)
                else event
            )

    def _finish(
        self,
        session_id: str,
        prepared: PreparedTurn,
        result: ModelResult,
    ) -> AgentTurn:

        # Solo se guarda cuando el modelo terminó de responder.
        # El contexto documental no se guarda en el historial.
        self.store.append(session_id, prepared.user)

        self.store.append(
            session_id,
            {
                "role": "assistant",
                "content": result.reply.answer,
            },
        )

        return AgentTurn(
            reply=result.reply,
            usage=prepared.rewrite_usage + result.usage,
            citations=_citations_from(
                result.reply.sources,
                prepared.hits,
            ),
        )


def _context_message(hits: list[SearchHit]) -> str:
    if not hits:
        return "No se encontraron fragmentos del corpus para esta pregunta."

    blocks = [
        f"[{number}] {hit.chunk.source}\n{hit.chunk.content}"
        for number, hit in enumerate(hits, start=1)
    ]

    return "\n\n".join([CONTEXT_HEADER, *blocks])


def _citations_from(
    numbers: list[int],
    hits: list[SearchHit],
) -> list[Citation]:

    # Descarta números inexistentes y elimina duplicados.
    cited_chunks = [
        hits[number - 1].chunk
        for number in dict.fromkeys(numbers)
        if 1 <= number <= len(hits)
    ]

    return [
        Citation(
            source=chunk.source,
            section=chunk.section,
            chunk_id=chunk.id,
        )
        for chunk in cited_chunks
    ]
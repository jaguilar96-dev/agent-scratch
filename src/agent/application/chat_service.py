import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import jsonschema
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from agent.application.react_runtime import ReactRuntime
from agent.application.redaction import redact_personal_data
from agent.domain.errors import AgentError, ErrorKind
from agent.domain.guardrail import GuardLayer, GuardVerdict
from agent.domain.knowledge import Citation, SearchHit
from agent.domain.models import (
    AgentReply,
    AgentTurn,
    AnswerDelta,
    Conversation,
    ConversationSummary,
    Decision,
    ExecutionState,
    Intent,
    IntentDetected,
    Message,
    ModelResult,
    PendingActionRecord,
    Skill,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolStatus,
    TurnEvent,
    Usage,
)
from agent.domain.ports import (
    AgentRuntime,
    ChatModel,
    ConversationStore,
    Embedder,
    Guardrail,
    KnowledgeBase,
    PendingActions,
    QueryRewriter,
    Tools,
)

log = logging.getLogger(__name__)
# S10: la API de OpenTelemetry es neutral (no sabe de Azure). Sin un exportador configurado, los spans no hacen nada.
tracer = trace.get_tracer(__name__)

MAX_TOOL_ROUNDS = 5  # criterio de terminación sin skill: sin esto, un modelo confundido pide tools para siempre
TOOL_MEMORY_CHARS = 600  # cuánto de cada resultado se recuerda en los turnos siguientes
TOOL_RETRIES = 1  # S8: una consulta que falla por conexión o timeout se reintenta una vez; una acción sensible, nunca
TOOL_RETRY_DELAY_S = 0.5
RETRYABLE = {ErrorKind.UPSTREAM, ErrorKind.TIMEOUT}  # fallas pasajeras del MCP; un error de negocio no mejora reintentando
SESSION_CUSTOMER = re.compile(r"\ACliente de la sesión: (CUS-[0-9]{4})\.\n")
RESERVED_QUERY = "Consulta reservada"

REWRITE_PROMPT = (
    "Reescribe la última pregunta del cliente para que se entienda sola, sin leer la conversación. "
    "Conserva los productos, montos y fechas que se mencionaron antes. No la respondas."
)
CONTEXT_HEADER = (
    "Fragmentos del corpus para la última pregunta. Si es product_question, responde solo con ellos y pon en "
    "el campo sources los identificadores de los fragmentos que usaste. Si el cliente pide un dato concreto "
    "y aparece en los fragmentos, inclúyelo en la respuesta. Si falta, dilo."
)
TOOLS_HEADER = (
    "Tienes tools del banco para consultar los datos del cliente y para pedir acciones. Para datos del cliente usa las "
    "tools: nunca inventes montos, fechas ni estados. Si ninguna tool sirve para lo que piden, dilo. Una acción sensible "
    "se pide con su tool solo cuando el cliente la pidió o la confirmó; entonces pídela sin volver a preguntar. Queda "
    "pendiente de aprobación de un asesor: díselo y no digas que ya se hizo. Solo una acción espera al asesor a la vez."
)
TOOL_MEMORY_HEADER = "Datos que devolvieron las tools en ese turno; si todavía sirven, úsalos sin volver a pedirlos:"
DECISION_HEADER = (
    "El asesor ya decidió la acción sensible que quedó pendiente. Con este resultado, dile al cliente en una o dos "
    "frases qué pasó, sin agregar nada que el resultado no diga: una solicitud registrada queda para que el banco la "
    "procese, no aplicada. No la vuelvas a pedir."
)
REJECTED = json.dumps({"status": "rechazada", "detail": "El asesor rechazó la acción: no se ejecutó."}, ensure_ascii=False)
ONE_PENDING = "Ya hay una acción esperando la decisión del asesor: no se pide otra hasta que la decida."
UNAVAILABLE = "El servicio del banco no respondió. Pide al cliente que lo intente más tarde."
UNCONFIRMED = (
    "El servicio del banco no respondió y no hay confirmación de que la acción se haya hecho. No la vuelvas a pedir: "
    "dile al cliente que un asesor la va a revisar."
)
# S12: lo que recibe el cliente cuando un guardrail bloquea. No dice qué pregunta se activó: eso ayudaría a quien ataca
REFUSAL = "No puedo ayudarte con eso. Si tienes una consulta sobre nuestros productos o sobre tus datos, cuéntame."


@dataclass(frozen=True)
class CustomerContext:
    id: str
    card_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdvisorRequest:
    record: PendingActionRecord
    customer_id: str
    messages: list[Message]

    @property
    def execution_state(self) -> ExecutionState | None:
        if self.record.decision is not Decision.APPROVE:
            return None
        if self.record.execution_result is None:
            return ExecutionState.PROCESSING
        if self.record.execution_status == "error":
            return ExecutionState.ERROR
        if self.record.execution_status == "unconfirmed":
            return ExecutionState.UNCONFIRMED
        if _json_object(self.record.execution_result).get("status") == "registered":
            return ExecutionState.REGISTERED
        return ExecutionState.CONFIRMED


@dataclass(frozen=True)
class PreparedTurn:
    """Lo que se arma antes de llamar al modelo: la pregunta, los mensajes con el contexto y lo que se encontró."""

    user: Message | None  # None cuando el turno lo abre la decisión del asesor, no un mensaje del cliente (S8)
    messages: list[Message]
    hits: list[SearchHit]
    rewrite_usage: Usage
    customer: CustomerContext | None = None


class ChatService:
    """Caso de uso: resolver un turno de conversación con RAG y tools. Solo conoce puertos, nunca infraestructura."""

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
        tools: Tools | None = None,  # sin tools (MCP_URL vacío), el agente responde solo con RAG
        skill: Skill | None = None,  # S7: la skill del dominio; sin ella, todas las tools de tu dominio y MAX_TOOL_ROUNDS
        runtime: AgentRuntime | None = None,  # S7: Agent Framework; por defecto, el ciclo ReAct propio sobre model
        guardrail: Guardrail | None = None,  # S12: revisa el mensaje y la respuesta; sin él, GUARDRAILS=off
        *,
        pending_actions: PendingActions,
    ) -> None:
        self.guardrail = guardrail
        self.rewriter = rewriter
        self.embedder = embedder
        self.knowledge_base = knowledge_base
        self.store = store
        self.pending_actions = pending_actions
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.top_k = top_k
        self.tools = tools
        self.skill = skill
        self.runtime = runtime or ReactRuntime(model)
        self.tool_definitions = [
            tool for tool in (tools.definitions() if tools else []) if skill is None or tool.name in skill.tools
        ]
        self.max_tool_rounds = skill.max_tool_rounds if skill else MAX_TOOL_ROUNDS

    def create_conversation(self, customer_id: str) -> ConversationSummary:
        return self.store.create(customer_id, str(uuid4()))

    def list_conversations(self, customer_id: str) -> list[ConversationSummary]:
        return self.store.list_for_customer(customer_id)

    def open_conversation(self, customer_id: str, session_id: str) -> Conversation:
        return self.store.open(customer_id, session_id)

    def conversation_customer(self, session_id: str) -> str | None:
        return self.store.find_customer(session_id)

    def list_advisor_requests(self, *, attended: bool, limit: int, offset: int) -> tuple[list[AdvisorRequest], int | None]:
        items: list[AdvisorRequest] = []
        visible = 0
        bank_offset = 0
        batch_size = 100
        while True:
            rows = self.pending_actions.list_actions(attended=attended, limit=batch_size, offset=bank_offset)
            for row in rows:
                request = self._verified_request(row)
                if request is None:
                    continue
                visible += 1
                if visible <= offset:
                    continue
                if len(items) == limit:
                    return items, offset + limit
                items.append(request)
            if len(rows) < batch_size:
                return items, None
            bank_offset += len(rows)

    def advisor_request(self, session_id: str, action_id: str) -> AdvisorRequest:
        row = self.pending_actions.get(session_id, action_id)
        request = self._verified_request(row) if row else None
        if request is None:
            raise _action_not_found(action_id)
        return request

    def _verified_request(self, row: PendingActionRecord) -> AdvisorRequest | None:
        try:
            UUID(row.session_id)
            customer_id = row.customer_id or self.conversation_customer(row.session_id)
            if customer_id is None or not re.fullmatch(r"CUS-[0-9]{4}", customer_id):
                return None
            if row.call.arguments.get("customer_id", customer_id) != customer_id:
                return None
            conversation = self.open_conversation(customer_id, row.session_id)
        except ValueError:
            return None
        except AgentError as error:
            if error.kind is ErrorKind.NOT_FOUND:
                return None
            raise
        if row.customer_id is None:
            # Las filas anteriores a la migración no tienen marcador de solicitud en el historial.
            published = conversation.summary.updated_at >= row.created_at and any(
                message["role"] == "assistant" for message in conversation.messages
            )
        else:
            published = any(message.get("pending_action_id") == row.call.id for message in conversation.messages)
        if not published:
            return None
        return AdvisorRequest(row, customer_id, conversation.messages)

    def handle(self, session_id: str, message: str, *, customer: CustomerContext | None = None) -> AgentTurn:
        *_, turn = self.handle_stream(session_id, message, customer=customer)
        return turn

    def handle_stream(
        self, session_id: str, message: str, *, customer: CustomerContext | None = None,
    ) -> Iterator[TurnEvent]:
        """Entrega la respuesta mientras el modelo la escribe; el último evento es el AgentTurn.

        Reescribir y buscar ocurren aquí mismo, antes de devolver los eventos: si fallan, el AgentError sale de inmediato
        y la API todavía puede responder con su código HTTP (502, 504, 429).

        S10: el turno entero es un span (chat.turn), hijo del pedido HTTP: lo que tardó, lo que gastó y si falló, aunque
        falle a mitad del streaming. No se hace current entre un evento y otro: cada evento puede salir desde otro hilo.
        """
        span = tracer.start_span("chat.turn", attributes={"session.id": session_id})
        try:
            with trace.use_span(span, record_exception=False, set_status_on_exception=False):
                conversation = self.open_conversation(customer.id, session_id) if customer else None
                if self.guardrail and self._guard(span, self.guardrail.check_input, message).blocked:
                    log.warning("trayectoria %s: bloqueado por el guardrail de entrada", session_id)
                    if customer:
                        self.store.append_turn(session_id, [
                            {"role": "user", "content": RESERVED_QUERY},
                            {"role": "assistant", "content": REFUSAL},
                        ], customer_id=customer.id)
                    return _traced(span, _streamed(_refusal(GuardLayer.INPUT)))
                history = conversation.messages if conversation else self.store.get(session_id)
                prepared = self._prepare(history, message, customer)
        except Exception as error:
            _failed(span, error)
            span.end()
            raise
        return _traced(span, self._answer(session_id, prepared, self.tool_definitions, self.max_tool_rounds, span))

    def resolve(
        self, session_id: str, action_id: str, decision: Decision, *, customer_id: str | None = None,
        advisor: str | None = None, reason: str | None = None,
    ) -> AgentTurn:
        """S8: el asesor aprueba o rechaza la acción sensible pendiente; el modelo le cuenta al cliente qué pasó."""
        attributes = {"session.id": session_id, "agent.decision": decision.value}
        with tracer.start_as_current_span(  # S10: la decisión es su propio span, como un turno
            "chat.decision", attributes=attributes, record_exception=False, set_status_on_exception=False
        ) as span:
            try:
                turn = self._decide(session_id, action_id, decision, span, customer_id, advisor=advisor, reason=reason)
            except Exception as error:
                _failed(span, error)
                raise
            _record(span, turn)
            return turn

    def _decide(
        self, session_id: str, action_id: str, decision: Decision, span: Span, customer_id: str | None,
        *, advisor: str | None, reason: str | None,
    ) -> AgentTurn:
        row = self.pending_actions.get(session_id, action_id)
        if row is None or (row.customer_id is not None and row.customer_id != customer_id):
            raise _action_not_found(action_id)
        if customer_id is not None:
            request = self._verified_request(row)
            if request is None or request.customer_id != customer_id:
                raise _action_not_found(action_id)
        if decision is Decision.APPROVE and self.tools is None:
            if row.decision is None:
                raise AgentError(ErrorKind.UPSTREAM, "El servicio del banco no está disponible para aprobar la acción.")
            call = None
        else:
            call = self.pending_actions.decide(session_id, action_id, decision, advisor=advisor, reason=reason)
        if call is None:
            if customer_id is None:
                raise _action_not_found(action_id)
            result = self._previous_decision(session_id, action_id, decision)
        elif decision is Decision.APPROVE:
            result = _traced_tool(call, span, lambda: self._execute_approved(session_id, call))
        else:
            result = ToolResult(call=call, status=ToolStatus.REJECTED, content=REJECTED)
        log.info("trayectoria %s: decisión del asesor → %s %s", session_id, result.call.name, result.status)
        memory = {"role": "system", "content": _tool_memory([result])}
        if customer_id is not None:
            answer = _decision_answer(result, decision)
            memory["resolved_action_id"] = action_id
            self.store.append_turn(session_id, [memory, {"role": "assistant", "content": answer}], customer_id=customer_id)
            return AgentTurn(
                reply=AgentReply(intent=Intent.SENSITIVE_ACTION, answer=answer, sources=[]), usage=Usage(), tools=[result],
            )

        # La consola usa el modelo para explicar el resultado. Guarda primero lo que devolvió el banco.
        self.store.append(session_id, memory)
        recent = self.store.get(session_id)[-self.max_turns * 2 :]
        decided: Message = {"role": "system", "content": DECISION_HEADER}
        prepared = PreparedTurn(user=None, messages=[*self._system(), *recent, decided], hits=[], rewrite_usage=Usage())
        *_, turn = self._answer(session_id, prepared, tools=[], max_rounds=1, span=span)  # sin tools: solo cuenta lo que pasó
        return turn.model_copy(update={"tools": [result]})

    def _previous_decision(self, session_id: str, action_id: str, decision: Decision) -> ToolResult:
        outcome = self.pending_actions.outcome(session_id, action_id)
        if outcome is None or outcome.decision is not decision:
            raise _action_not_found(action_id)
        if decision is Decision.REJECT:
            return ToolResult(call=outcome.call, status=ToolStatus.REJECTED, content=REJECTED)
        if outcome.execution_result is None:
            raise AgentError(ErrorKind.CONFLICT, "La aprobación se registró y el resultado todavía no está disponible.")
        status = ToolStatus.OK if outcome.execution_status == "ok" else ToolStatus.ERROR
        return ToolResult(call=outcome.call, status=status, content=outcome.execution_result)

    def _execute_approved(self, session_id: str, call: ToolCall) -> ToolResult:
        assert self.tools is not None
        try:
            result = self.tools.call(call)
        except AgentError as error:
            if error.kind not in RETRYABLE:
                raise
            log.warning("No se pudo confirmar la ejecución de %s: %s", call.name, error)
            confirmed = False
        else:
            confirmed = result.status is not ToolStatus.OK or bool(_tool_data(result))
        if not confirmed:
            result = _error(call, UNCONFIRMED)
        self.pending_actions.record_result(session_id, result, confirmed=confirmed)
        return result

    def _system(self) -> list[Message]:
        system: list[Message] = [{"role": "system", "content": self.system_prompt}]
        if self.tool_definitions:
            system.append({"role": "system", "content": TOOLS_HEADER})
        if self.skill:
            system.append({"role": "system", "content": self.skill.instructions})
        return system

    def _prepare(self, history: list[Message], message: str, customer: CustomerContext | None) -> PreparedTurn:
        user: Message = {"role": "user", "content": message}
        recent = history[-self.max_turns * 2 :]
        system = self._system()
        if customer:
            recent = [{"role": entry["role"], "content": entry["content"]} for entry in recent]
            system.append({
                "role": "system",
                "content": f"Cliente autenticado: {customer.id}. Tarjetas autorizadas: {', '.join(customer.card_ids) or 'ninguna'}.",
            })

        query, rewrite_usage = message, Usage()
        if recent:  # la primera pregunta ya se entiende sola: no se gasta una llamada en reescribirla
            rewritten = self.rewriter.rewrite([{"role": "system", "content": REWRITE_PROMPT}, *recent, user])
            query, rewrite_usage = rewritten.query, rewritten.usage
        hits = self.knowledge_base.search(query, self.embedder.embed([query])[0], self.top_k)

        context: Message = {"role": "system", "content": _context_message(hits)}
        messages = [*system, *recent, context, user]
        return PreparedTurn(user=user, messages=messages, hits=hits, rewrite_usage=rewrite_usage, customer=customer)

    def _answer(
        self, session_id: str, prepared: PreparedTurn, tools: list[ToolDefinition], max_rounds: int, span: Span
    ) -> Iterator[TurnEvent]:
        used: list[ToolResult] = []
        waiting = self.pending_actions.pending(session_id) if tools else None
        # Las sesiones antiguas pueden incluir el prefijo. La identidad verificada del portal siempre tiene prioridad.
        customer_id = prepared.customer.id if prepared.customer else None
        if customer_id is None and prepared.user is not None:
            if context := SESSION_CUSTOMER.match(prepared.user["content"]):
                customer_id = context[1]

        def run_tool(call: ToolCall) -> ToolResult:
            nonlocal waiting
            result = _traced_tool(call, span, lambda: self._run(call, tools, waiting, customer_id, prepared.customer))
            if result.status is ToolStatus.PENDING_APPROVAL:
                waiting = call
            return result

        # S12: con guardrail, la respuesta se revisa entera antes de mostrarla. Las tools tampoco salen antes: sus datos
        # son justo lo que una respuesta bloqueada no debe entregar
        checked = self.guardrail is not None
        held: list[TurnEvent] = []
        for event in self.runtime.run(prepared.messages, tools, run_tool, max_rounds):
            match event:
                case ModelResult():
                    turn = self._finish(session_id, prepared, *self._checked(prepared, event, span), used)
                    if checked:
                        if turn.blocked is None:
                            yield from held
                        yield from _streamed(turn)
                    else:
                        yield turn
                    return
                case ToolResult():
                    used.append(event)
                    if checked:
                        held.append(event)
                    else:
                        yield event
                case IntentDetected() | AnswerDelta() if checked:
                    continue
                case ToolCall() if checked:
                    held.append(event)
                case _:
                    yield event
        raise AgentError(ErrorKind.INVALID_OUTPUT, "el runtime terminó sin una respuesta del modelo")

    def _checked(self, prepared: PreparedTurn, result: ModelResult, span: Span) -> tuple[ModelResult, GuardLayer | None]:
        """S12: la respuesta del modelo, o la negativa si el guardrail de salida la bloquea."""
        if self.guardrail is None:
            return result, None
        message = prepared.user["content"] if prepared.user else ""
        if not self._guard(span, self.guardrail.check_output, message, result.reply.answer).blocked:
            return result, None
        return ModelResult(reply=REFUSAL_REPLY, usage=result.usage), GuardLayer.OUTPUT

    def _guard(self, parent: Span, check: Callable[..., GuardVerdict], *texts: str) -> GuardVerdict:
        """Un span por guardrail, hijo del turno. Sin el texto revisado: solo las probabilidades y lo que se activó."""
        verdict_span = tracer.start_span("guardrail", context=trace.set_span_in_context(parent))
        with trace.use_span(verdict_span, end_on_exit=True):
            verdict = check(*texts)
            verdict_span.update_name(f"guardrail.{verdict.layer.value}")
            verdict_span.set_attributes({
                "agent.guardrail.blocked": verdict.blocked,
                "agent.guardrail.flagged": ",".join(verdict.flagged),
                **{f"agent.guardrail.score.{name}": score for name, score in verdict.scores.items()},
            })
        return verdict

    def _run(
        self, call: ToolCall, tools: list[ToolDefinition], waiting: ToolCall | None, customer_id: str | None,
        customer: CustomerContext | None,
    ) -> ToolResult:
        """Las reglas de cada tool que pide el modelo, con cualquier runtime: que exista, sus argumentos y si es sensible."""
        definition = next((tool for tool in tools if tool.name == call.name), None)
        if definition is None or self.tools is None:  # una tool fuera de la skill tampoco existe para el modelo
            return _error(call, f"La tool {call.name} no existe.")
        if problem := _invalid_arguments(call.arguments, definition.parameters):  # input inválido: no llega al MCP
            return _error(call, f"Argumentos inválidos para {call.name}: {problem}. Corrígelos o pregúntale al cliente.")
        if customer_id and "customer_id" in call.arguments and call.arguments["customer_id"] != customer_id:
            return _error(call, "Solo puedes consultar o solicitar acciones para el cliente de la sesión.")
        if customer and "card_id" in call.arguments and call.arguments["card_id"] not in customer.card_ids:
            return _error(call, "La tarjeta no pertenece al cliente de la sesión.")
        if definition.sensitive:  # S8: no se ejecuta; queda esperando al asesor
            if waiting is not None:
                return _error(call, ONE_PENDING)
            if customer and call.name == "request_fee_refund" and not self._owns_fee(customer, call):
                return _error(call, "No se pudo verificar que la comisión pertenezca al cliente de la sesión.")
            return ToolResult(call=call, status=ToolStatus.PENDING_APPROVAL, content=_pending(call))
        result = self._call(call)
        if customer and call.name in {"get_claim_status", "get_request_status"}:
            if _tool_data(result).get("customer_id") != customer.id:
                return _error(call, "No se encontró esa solicitud para el cliente de la sesión.")
        return result

    def _owns_fee(self, customer: CustomerContext, call: ToolCall) -> bool:
        lookup = ToolCall(id=call.id, name="get_charged_fees", arguments={"customer_id": customer.id})
        fees = _tool_data(self._call(lookup)).get("result", [])
        return isinstance(fees, list) and any(
            isinstance(fee, dict) and fee.get("id") == call.arguments.get("fee_id") for fee in fees
        )

    def _call(self, call: ToolCall) -> ToolResult:
        """Ejecuta en el MCP. Una falla pasajera se reintenta; si sigue, el modelo se entera y el turno sigue."""
        assert self.tools is not None  # _run solo llega aquí con tools
        for attempt in range(1, TOOL_RETRIES + 2):
            try:
                return self.tools.call(call)
            except AgentError as error:
                if error.kind not in RETRYABLE:
                    raise
                log.warning("tool %s falló (intento %d de %d): %s", call.name, attempt, TOOL_RETRIES + 1, error)
                if attempt <= TOOL_RETRIES:
                    time.sleep(TOOL_RETRY_DELAY_S)
        return _error(call, UNAVAILABLE)

    def _finish(
        self, session_id: str, prepared: PreparedTurn, result: ModelResult, blocked: GuardLayer | None,
        tools: list[ToolResult],
    ) -> AgentTurn:
        # se guarda solo si el modelo terminó de responder: un error, aunque sea a mitad del streaming, no deja turnos
        # a medias. El contexto no se guarda: cada turno busca de nuevo, y el historial no crece con fragmentos viejos.
        # Los datos de las tools sí (memoria de trabajo): "pide la devolución de esa" necesita el FEE del turno anterior
        pending = None if blocked else next(
            (tool.call for tool in tools if tool.status is ToolStatus.PENDING_APPROVAL), None)
        customer_id = prepared.customer.id if prepared.customer else None
        if pending and not self.pending_actions.save(session_id, pending, customer_id=customer_id):
            raise AgentError(ErrorKind.CONFLICT, "La solicitud ya existe o la sesión tiene una acción pendiente.")
        citations = _citations_from(result.reply.sources, prepared.hits)
        messages: list[Message] = []
        title = None
        if prepared.user is not None:
            if prepared.customer and blocked:
                messages.append({"role": "user", "content": RESERVED_QUERY})
            else:
                messages.append(prepared.user)
                if prepared.customer and result.reply.intent not in {Intent.GREETING, Intent.OUT_OF_SCOPE}:
                    title = _conversation_title(prepared.user["content"])
        if not blocked:
            executed = [tool for tool in tools if tool.status is not ToolStatus.PENDING_APPROVAL]
            if executed:
                messages.append({"role": "system", "content": _tool_memory(executed)})
        assistant: Message = {"role": "assistant", "content": result.reply.answer}
        if customer_id is not None and pending is not None:
            assistant["pending_action_id"] = pending.id
        if prepared.customer and citations:
            assistant["citations"] = [citation.model_dump(mode="json") for citation in citations]
        messages.append(assistant)
        self.store.append_turn(session_id, messages, customer_id=customer_id, title=title)
        if prepared.user is not None:  # el turno de la decisión del asesor ya dejó su trayectoria en resolve
            log.info("trayectoria %s: %s → respuesta %s", session_id, _trajectory(tools), result.reply.intent)
        return AgentTurn(
            reply=result.reply,
            usage=prepared.rewrite_usage + result.usage,
            citations=citations,
            tools=[] if blocked else tools,  # S12: los datos de las tools de un turno bloqueado no salen por la API
            pending_action=pending,
            hits=prepared.hits,
            blocked=blocked,
        )


def _conversation_title(message: str) -> str:
    text = " ".join(redact_personal_data(message).split())
    return text if len(text) <= 72 else text[:71].rstrip() + "…"


def _action_not_found(action_id: str) -> AgentError:
    return AgentError(ErrorKind.NOT_FOUND, f"no hay una acción pendiente {action_id} en esta sesión")


def _tool_data(result: ToolResult) -> dict[str, Any]:
    if result.status is ToolStatus.OK:
        return _json_object(result.content)
    return {}


def _json_object(content: str) -> dict[str, Any]:
    try:
        data = json.loads(content)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _decision_answer(result: ToolResult, decision: Decision) -> str:
    if decision is Decision.REJECT:
        return "El asesor rechazó la solicitud. La acción no se ejecutó."
    if result.status is ToolStatus.OK:
        status = _tool_data(result).get("status")
        match status:
            case "registered":
                detail = "El banco registró la solicitud."
            case "blocked":
                detail = "La tarjeta quedó bloqueada de forma definitiva."
            case "temporarily_blocked":
                detail = "La tarjeta quedó bloqueada temporalmente."
            case "active" if result.call.name == "unblock_card_temp":
                detail = "La tarjeta quedó activa."
            case _:
                detail = "El banco confirmó la operación."
        return f"El asesor aprobó la solicitud. {detail}"
    return "El asesor aprobó la solicitud. El banco no confirmó que la acción se haya completado."


REFUSAL_REPLY = AgentReply(intent=Intent.OUT_OF_SCOPE, answer=REFUSAL, sources=[])


def _refusal(layer: GuardLayer) -> AgentTurn:
    return AgentTurn(reply=REFUSAL_REPLY, usage=Usage(), blocked=layer)


def _streamed(turn: AgentTurn) -> Iterator[TurnEvent]:
    """S12: la respuesta ya revisada, con los mismos eventos que el streaming, en un solo pedazo."""
    yield IntentDetected(intent=turn.reply.intent)
    yield AnswerDelta(text=turn.reply.answer)
    yield turn


def _traced(span: Span, events: Iterator[TurnEvent]) -> Iterator[TurnEvent]:
    """Cierra el span del turno cuando el turno termina, falla o el cliente corta el streaming."""
    try:
        for event in events:
            if isinstance(event, AgentTurn):
                _record(span, event)
            yield event
    except Exception as error:
        _failed(span, error)
        raise
    finally:
        span.end()


def _traced_tool(call: ToolCall, parent: Span, run: Callable[[], ToolResult]) -> ToolResult:
    """Un span por tool, hijo del turno aunque el runtime la llame desde otro hilo (Agent Framework usa su propio loop).

    Sin argumentos ni resultado en el span: pueden traer datos del cliente.
    """
    with tracer.start_as_current_span(f"tool {call.name}", context=trace.set_span_in_context(parent)) as span:
        result = run()
        span.set_attributes(
            {"gen_ai.tool.name": call.name, "gen_ai.tool.call.id": call.id, "agent.tool.status": result.status.value}
        )
        if result.status is ToolStatus.ERROR:
            span.set_status(Status(StatusCode.ERROR, "la tool respondió con error"))
        return result


def _record(span: Span, turn: AgentTurn) -> None:
    """Lo que se mira de cada turno en App Insights. Sin el texto de la conversación: solo medidas e identificadores."""
    span.set_attributes(
        {
            "agent.intent": turn.reply.intent.value,
            "gen_ai.usage.input_tokens": turn.usage.prompt_tokens,
            "gen_ai.usage.output_tokens": turn.usage.completion_tokens,
            "agent.llm_calls": turn.usage.llm_calls,
            "agent.latency_ms": turn.usage.latency_ms,
            "agent.models": ",".join(turn.usage.models),
            "agent.tools": " ".join(f"{tool.call.name}:{tool.status.value}" for tool in turn.tools),
            "agent.citations": len(turn.citations),
            "agent.pending_action": turn.pending_action.name if turn.pending_action else "",
            "agent.blocked": turn.blocked.value if turn.blocked else "",  # S12: input, output o vacío
        }
    )
    span.set_status(StatusCode.OK)


def _failed(span: Span, error: Exception) -> None:
    span.record_exception(error)
    span.set_status(Status(StatusCode.ERROR, str(error)[:200]))
    span.set_attribute("agent.error", error.kind.value if isinstance(error, AgentError) else type(error).__name__)


def _invalid_arguments(arguments: dict[str, Any], schema: dict[str, Any]) -> str | None:
    """Qué está mal en los argumentos, según el JSON Schema de la tool; None si cumplen."""
    try:
        jsonschema.validate(arguments, schema)
    except jsonschema.ValidationError as error:
        return error.message
    return None


def _error(call: ToolCall, detail: str) -> ToolResult:
    return ToolResult(call=call, status=ToolStatus.ERROR, content=json.dumps({"error": detail}, ensure_ascii=False))


def _pending(call: ToolCall) -> str:
    detail = ("Acción sensible: no se ejecutó ni se registró todavía. Dile al cliente que la pediste y que un asesor "
              "la va a revisar.")
    return json.dumps({"status": "pendiente_aprobacion", "action_id": call.id, "detail": detail}, ensure_ascii=False)


def _trajectory(results: list[ToolResult]) -> str:
    """Cada paso del turno en una línea del log: qué tool, en qué orden y cómo terminó."""
    return " → ".join(f"{result.call.name} {result.status}" for result in results) or "sin tools"


def _tool_memory(results: list[ToolResult]) -> str:
    # ponytail: recorta cada resultado; si un dominio necesita listas largas, resumirlas con el modelo
    lines = [
        f"- {result.call.name}({json.dumps(result.call.arguments, ensure_ascii=False)}) → {result.status}: "
        f"{result.content[:TOOL_MEMORY_CHARS]}"
        for result in results
    ]
    return "\n".join([TOOL_MEMORY_HEADER, *lines])


def _context_message(hits: list[SearchHit]) -> str:
    if not hits:
        return "No se encontraron fragmentos del corpus para esta pregunta."
    blocks = [f"[{number}] {hit.chunk.source}\n{hit.chunk.content}" for number, hit in enumerate(hits, start=1)]
    return "\n\n".join([CONTEXT_HEADER, *blocks])


def _citations_from(numbers: list[int], hits: list[SearchHit]) -> list[Citation]:
    # el modelo solo elige números; uno que no existe se descarta, así ninguna cita es inventada
    cited_chunks = [hits[number - 1].chunk for number in dict.fromkeys(numbers) if 1 <= number <= len(hits)]
    return [Citation(source=chunk.source, section=chunk.section, chunk_id=chunk.id) for chunk in cited_chunks]

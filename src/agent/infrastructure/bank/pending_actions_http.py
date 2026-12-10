"""Adaptador HTTP para las acciones que revisa el asesor."""

from urllib.parse import quote, urlencode

import httpx
from pydantic import TypeAdapter

from agent.domain.errors import AgentError, ErrorKind
from agent.domain.models import ActionOutcome, Decision, ToolCall, ToolResult
from agent.infrastructure.config.settings import BankSettings

PENDING_CALL = TypeAdapter(ToolCall | None)
ACTION_OUTCOME = TypeAdapter(ActionOutcome | None)
SAVED = TypeAdapter(bool)


class HttpPendingActions:
    def __init__(self, settings: BankSettings) -> None:
        self.url = settings.api_url
        token = settings.api_token.get_secret_value()
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def pending(self, session_id: str) -> ToolCall | None:
        response = self._request("GET", session_id)
        return self._parse(PENDING_CALL, response)

    def save(self, session_id: str, call: ToolCall) -> bool:
        response = self._request("POST", session_id, payload=call.model_dump(mode="json"))
        return self._parse(SAVED, response)

    def decide(self, session_id: str, action_id: str, decision: Decision) -> ToolCall | None:
        response = self._request("POST", session_id, "/decision", {"action_id": action_id, "decision": decision.value})
        return self._parse(PENDING_CALL, response)

    def outcome(self, session_id: str, action_id: str) -> ActionOutcome | None:
        query = urlencode({"action_id": action_id})
        response = self._request("GET", session_id, f"/decision?{query}")
        return self._parse(ACTION_OUTCOME, response)

    def record_result(self, session_id: str, result: ToolResult, *, confirmed: bool = True) -> None:
        payload = result.model_dump(mode="json")
        if not confirmed:
            payload["confirmed"] = False
        self._request("POST", session_id, "/result", payload)

    def _request(self, method: str, session_id: str, suffix: str = "", payload: dict | None = None) -> httpx.Response:
        path = f"/sessions/{quote(session_id, safe='')}/pending-actions{suffix}"
        try:
            with httpx.Client(base_url=self.url, headers=self.headers, timeout=10, trust_env=False) as client:
                response = client.request(method, path, json=payload)
                response.raise_for_status()
                return response
        except httpx.TimeoutException as error:
            raise AgentError(ErrorKind.TIMEOUT, "La API del banco tardó en responder sobre la acción pendiente.") from error
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise AgentError(ErrorKind.UPSTREAM, "No se pudo acceder a las acciones pendientes en la API del banco.") from error

    @staticmethod
    def _parse[T](adapter: TypeAdapter[T], response: httpx.Response) -> T:
        try:
            return adapter.validate_json(response.content)
        except ValueError as error:
            raise AgentError(ErrorKind.INVALID_OUTPUT, "La API del banco devolvió una respuesta inválida.") from error

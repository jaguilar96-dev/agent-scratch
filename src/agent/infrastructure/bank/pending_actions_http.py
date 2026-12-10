"""Adaptador HTTP para las acciones que revisa el asesor."""

from urllib.parse import quote

import httpx
from pydantic import TypeAdapter

from agent.domain.errors import AgentError, ErrorKind
from agent.domain.models import ActionOutcome, Decision, PendingActionRecord, ToolCall, ToolResult
from agent.infrastructure.config.settings import BankSettings

PENDING_CALL = TypeAdapter(ToolCall | None)
ACTION_OUTCOME = TypeAdapter(ActionOutcome | None)
ACTION_RECORD = TypeAdapter(PendingActionRecord | None)
ACTION_RECORDS = TypeAdapter(list[PendingActionRecord])
SAVED = TypeAdapter(bool)


class HttpPendingActions:
    def __init__(self, settings: BankSettings) -> None:
        self.url = settings.api_url
        token = settings.api_token.get_secret_value()
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def pending(self, session_id: str) -> ToolCall | None:
        response = self._request("GET", _session_path(session_id))
        return self._parse(PENDING_CALL, response)

    def save(self, session_id: str, call: ToolCall, *, customer_id: str | None = None) -> bool:
        response = self._request(
            "POST", _session_path(session_id), call.model_dump(mode="json"),
            params={"customer_id": customer_id} if customer_id else None,
        )
        return self._parse(SAVED, response)

    def decide(
        self, session_id: str, action_id: str, decision: Decision, *,
        advisor: str | None = None, reason: str | None = None,
    ) -> ToolCall | None:
        response = self._request("POST", f"{_session_path(session_id)}/decision", {
            "action_id": action_id, "decision": decision.value, "advisor": advisor, "reason": reason,
        })
        return self._parse(PENDING_CALL, response)

    def outcome(self, session_id: str, action_id: str) -> ActionOutcome | None:
        response = self._request("GET", f"{_session_path(session_id)}/decision", params={"action_id": action_id})
        return self._parse(ACTION_OUTCOME, response)

    def get(self, session_id: str, action_id: str) -> PendingActionRecord | None:
        response = self._request("GET", f"{_session_path(session_id)}/detail", params={"action_id": action_id})
        return self._parse(ACTION_RECORD, response)

    def list_actions(self, *, attended: bool, limit: int, offset: int) -> list[PendingActionRecord]:
        response = self._request("GET", "/pending-actions", params={"attended": attended, "limit": limit, "offset": offset})
        return self._parse(ACTION_RECORDS, response)

    def record_result(self, session_id: str, result: ToolResult, *, confirmed: bool = True) -> None:
        payload = result.model_dump(mode="json")
        if not confirmed:
            payload["confirmed"] = False
        self._request("POST", f"{_session_path(session_id)}/result", payload)

    def _request(
        self, method: str, path: str, payload: dict | None = None, *, params: dict | None = None,
    ) -> httpx.Response:
        try:
            with httpx.Client(base_url=self.url, headers=self.headers, timeout=10, trust_env=False) as client:
                response = client.request(method, path, json=payload, params=params)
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


def _session_path(session_id: str) -> str:
    return f"/sessions/{quote(session_id, safe='')}/pending-actions"

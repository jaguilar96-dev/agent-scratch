from copy import deepcopy

import pytest
from azure.core import MatchConditions
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosHttpResponseError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

from agent.domain.errors import AgentError, ErrorKind
from agent.infrastructure.persistence.cosmos_store import CosmosConversationStore


class FakeContainer:
    """The part of ContainerProxy the store uses, with the items in a dict keyed by (partition, id)."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict] = {}
        self.before_replace = None
        self.etag = 0

    def read_item(self, item: str, partition_key: str) -> dict:
        try:
            return deepcopy(self.items[(partition_key, item)])
        except KeyError:
            raise CosmosResourceNotFoundError(message="not found") from None

    def upsert_item(self, body: dict) -> dict:
        self.etag += 1
        stored = deepcopy(body) | {"_etag": str(self.etag)}
        self.items[(body["userId"], body["id"])] = stored
        return deepcopy(stored)

    def create_item(self, body: dict) -> dict:
        if (body["userId"], body["id"]) in self.items:
            raise CosmosResourceExistsError(message="already exists")
        return self.upsert_item(body)

    def replace_item(self, item: str, body: dict, *, etag: str, match_condition: MatchConditions) -> dict:
        assert match_condition is MatchConditions.IfNotModified
        if hook := self.before_replace:
            self.before_replace = None
            hook()
        if self.items[(body["userId"], item)]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(message="document changed")
        return self.upsert_item(body)

    def query_items(self, *, query, parameters, partition_key=None, enable_cross_partition_query=False):
        if partition_key is not None:
            assert "SELECT c.id, c.title, c.updatedAt" in query
            assert "ORDER BY c.updatedAt DESC" in query
            rows = [
                {key: document[key] for key in ("id", "title", "updatedAt")}
                for (owner, _), document in self.items.items() if owner == partition_key
            ]
            return sorted(rows, key=lambda row: row["updatedAt"], reverse=True)
        assert enable_cross_partition_query
        assert "c.id = @id AND c.userId != @id" in query
        session_id = parameters[0]["value"]
        assert "TOP 2" in query
        return [owner for owner, id_ in self.items if id_ == session_id and owner != id_][:2]


class BrokenContainer:
    def read_item(self, item: str, partition_key: str) -> dict:
        raise CosmosHttpResponseError(status_code=403, message="forbidden")


def store(container=None) -> CosmosConversationStore:
    return CosmosConversationStore(container or FakeContainer())


def test_new_session_has_no_history():
    assert store().get("s1") == []


def test_append_keeps_order_and_isolates_sessions():
    container = FakeContainer()
    s = store(container)
    s.append("s1", {"role": "user", "content": "hola"})
    s.append("s1", {"role": "assistant", "content": "qué tal"})
    s.append("s2", {"role": "user", "content": "otra"})

    assert s.get("s1") == [{"role": "user", "content": "hola"}, {"role": "assistant", "content": "qué tal"}]
    assert s.get("s2") == [{"role": "user", "content": "otra"}]
    # the container partition is /userId: the agent has no users, the session is the partition
    assert container.items[("s1", "s1")]["userId"] == "s1"
    assert "pending" not in container.items[("s1", "s1")]


def test_history_survives_a_new_store_on_the_same_container():
    container = FakeContainer()
    store(container).append("s1", {"role": "user", "content": "hola"})

    other_replica = store(container)
    assert other_replica.get("s1") == [{"role": "user", "content": "hola"}]


def test_portal_writes_retry_a_conflict_without_losing_the_decision_or_the_turn():
    container = FakeContainer()
    first, second = store(container), store(container)
    first.create("CUS-1001", "chat")
    decision = {"role": "assistant", "content": "El asesor rechazó la solicitud."}
    container.before_replace = lambda: second.append_turn("chat", [decision], customer_id="CUS-1001")
    turn = [{"role": "user", "content": "¿Cuál es el plazo?"}, {"role": "assistant", "content": "15 días"}]
    first.append_turn("chat", turn, customer_id="CUS-1001", title="¿Cuál es el plazo?")

    assert second.open("CUS-1001", "chat").messages == [decision, *turn]
    assert second.list_for_customer("CUS-1001")[0].title == "¿Cuál es el plazo?"
    assert second.list_for_customer("CUS-1002") == []
    assert second.find_customer("chat") == "CUS-1001"
    assert second.get("chat") == []


def test_old_documents_with_pending_keep_their_history():
    container = FakeContainer()
    legacy_pending = {"id": "c1", "name": "block_card", "arguments": {"card": "1234"}}
    container.upsert_item({"id": "s1", "userId": "s1", "messages": [], "pending": legacy_pending})
    s = store(container)
    s.append("s1", {"role": "user", "content": "hola"})
    assert s.get("s1") == [{"role": "user", "content": "hola"}]
    assert container.items[("s1", "s1")]["pending"] == legacy_pending


def test_cosmos_failure_becomes_an_upstream_agent_error():
    with pytest.raises(AgentError) as error:
        store(BrokenContainer()).get("s1")
    assert error.value.kind is ErrorKind.UPSTREAM


def test_without_cosmos_endpoint_the_store_is_in_memory():
    from agent.infrastructure.bootstrap import build_store
    from agent.infrastructure.config.settings import CosmosSettings
    from agent.infrastructure.persistence.in_memory_store import InMemoryConversationStore

    assert isinstance(build_store(CosmosSettings(_env_file=None, endpoint="")), InMemoryConversationStore)


def test_cosmos_endpoint_without_database_or_container_does_not_start():
    from agent.infrastructure.bootstrap import build_store
    from agent.infrastructure.config.settings import CosmosSettings

    settings = CosmosSettings(_env_file=None, endpoint="https://x.documents.azure.com:443/", database="workshop", container="")
    with pytest.raises(RuntimeError, match="COSMOS_ENDPOINT requiere COSMOS_DATABASE y COSMOS_CONTAINER"):
        build_store(settings)

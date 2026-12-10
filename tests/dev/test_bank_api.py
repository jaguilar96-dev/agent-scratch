import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from agent.infrastructure.config.settings import BankSettings
from dev.api.bank_api import create_app
from dev.api.database import initialize_database


def test_bank_api_migrates_movements_from_v1_without_reseeding(tmp_path):
    path = tmp_path / "v1.sqlite3"
    initialize_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE pending_actions")
        db.execute("PRAGMA user_version = 1")
        db.execute("UPDATE transactions SET description = 'Descriptor editado' WHERE operation_number = 'OP-781245'")
        original = db.execute("SELECT * FROM transactions ORDER BY id").fetchall()

    client = TestClient(create_app(BankSettings(_env_file=None, db_path=path, api_token="")))
    response = client.get("/customers/CUS-1001/transactions/detail", params={"reference": "OP-781245"})
    assert response.json()["description"] == "Descriptor editado"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM pending_actions").fetchone() == (0,)
        assert db.execute("SELECT * FROM transactions ORDER BY id").fetchall() == original


def test_initialization_preserves_pending_actions_in_a_database_without_transactions(tmp_path):
    path = tmp_path / "bank.sqlite3"
    initialize_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE transactions")
        db.execute("""
            INSERT INTO pending_actions (session_id, action_id, tool_name, arguments)
            VALUES ('session', 'action', 'block_card', '{}')
            """)

    initialize_database(path)
    initialize_database(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM transactions").fetchone() == (157,)
        assert db.execute("SELECT session_id, action_id FROM pending_actions").fetchall() == [("session", "action")]


def test_pending_actions_require_the_configured_bank_token(tmp_path):
    settings = BankSettings(_env_file=None, db_path=tmp_path / "bank.sqlite3", api_token="bank-test-token")
    client = TestClient(create_app(settings))
    endpoint = "/sessions/session/pending-actions"

    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers={"Authorization": "Bearer bank-test-token"}).json() is None
    for path in ("/pending-actions?attended=false", f"{endpoint}/detail?action_id=missing"):
        assert client.get(path).status_code == 401


def test_migration_of_v2_preserves_existing_approval_and_bank_detail(tmp_path):
    path = tmp_path / "v2.sqlite3"
    initialize_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        for column in ("customer_id", "advisor", "reason"):
            db.execute(f"ALTER TABLE pending_actions DROP COLUMN {column}")
        db.execute("PRAGMA user_version = 2")
        db.execute("""
            INSERT INTO pending_actions (
                session_id, action_id, tool_name, arguments, decision, decided_at, execution_status, execution_result
            ) VALUES ('session', 'claim', 'file_claim', '{}', 'approve', CURRENT_TIMESTAMP, 'ok', '{"status":"registered"}')
            """)

    client = TestClient(create_app(BankSettings(_env_file=None, db_path=path, api_token="bank-test-token")))
    endpoint = "/sessions/session/pending-actions"
    headers = {"Authorization": "Bearer bank-test-token"}
    response = client.get(f"{endpoint}/detail", params={"action_id": "claim"}, headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["customer_id"] is data["advisor"] is data["reason"] is None
    assert (data["decision"], data["execution_status"], data["execution_result"]) == (
        "approve", "ok", '{"status":"registered"}',
    )
    assert client.get("/pending-actions", params={"attended": "true"}, headers=headers).json() == [data]

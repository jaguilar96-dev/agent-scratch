import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from agent.domain.errors import AgentError, ErrorKind
from agent.domain.models import Decision, ToolCall, ToolResult


def migrate_pending_actions(db: sqlite3.Connection) -> None:
    """Agrega la tabla dentro de la transacción de inicialización del llamador."""
    if db.execute("PRAGMA user_version").fetchone()[0] >= 2:
        return
    db.execute("""
        CREATE TABLE pending_actions (
            session_id TEXT NOT NULL,
            action_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            arguments TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            decision TEXT CHECK (decision IN ('approve', 'reject')),
            decided_at TEXT,
            execution_status TEXT CHECK (execution_status IN ('unconfirmed', 'ok', 'error')),
            execution_result TEXT,
            PRIMARY KEY (session_id, action_id)
        )
        """)
    db.execute("CREATE UNIQUE INDEX pending_actions_by_session ON pending_actions(session_id) WHERE decision IS NULL")
    db.execute("PRAGMA user_version = 2")


class SqlitePendingActions:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            migrate_pending_actions(db)

    def pending(self, session_id: str) -> ToolCall | None:
        with self._database() as db:
            row = db.execute("""
                SELECT action_id, tool_name, arguments FROM pending_actions
                WHERE session_id = ? AND decision IS NULL
                """, (session_id,)).fetchone()
        return _tool_call(row) if row else None

    def save(self, session_id: str, call: ToolCall) -> bool:
        with self._database() as db:
            inserted = db.execute("""
                INSERT INTO pending_actions (session_id, action_id, tool_name, arguments)
                VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING
                """, (session_id, call.id, call.name, json.dumps(call.arguments, ensure_ascii=False)))
            return inserted.rowcount == 1

    def decide(self, session_id: str, action_id: str, decision: Decision) -> ToolCall | None:
        with self._database() as db, closing(db.execute("""
            UPDATE pending_actions
            SET decision = ?, decided_at = CURRENT_TIMESTAMP,
                execution_status = CASE WHEN ? = 'approve' THEN 'unconfirmed' END
            WHERE session_id = ? AND action_id = ? AND decision IS NULL
            RETURNING action_id, tool_name, arguments
            """, (decision.value, decision.value, session_id, action_id))) as updated:
            row = updated.fetchone()
        return _tool_call(row) if row else None

    def record_result(self, session_id: str, result: ToolResult) -> None:
        with self._database() as db:
            db.execute("""
                UPDATE pending_actions SET execution_status = ?, execution_result = ?
                WHERE session_id = ? AND action_id = ? AND execution_status = 'unconfirmed'
                """, (result.status.value, result.content, session_id, result.call.id))

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                yield db
        except sqlite3.Error as error:
            raise AgentError(ErrorKind.UPSTREAM, "No se pudo acceder a las acciones pendientes en SQLite.") from error


def _tool_call(row: tuple[str, str, str]) -> ToolCall:
    action_id, tool_name, arguments = row
    return ToolCall(id=action_id, name=tool_name, arguments=json.loads(arguments))

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from agent.domain.models import ActionOutcome, Decision, ToolCall, ToolResult


class PendingActionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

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

    def outcome(self, session_id: str, action_id: str) -> ActionOutcome | None:
        with self._database() as db:
            row = db.execute("""
                SELECT action_id, tool_name, arguments, decision, execution_status, execution_result
                FROM pending_actions WHERE session_id = ? AND action_id = ? AND decision IS NOT NULL
                """, (session_id, action_id)).fetchone()
        if row is None:
            return None
        return ActionOutcome(
            decision=row[3], call=_tool_call(row[:3]), execution_status=row[4], execution_result=row[5],
        )

    def record_result(self, session_id: str, result: ToolResult, *, confirmed: bool = True) -> None:
        status = result.status.value if confirmed else "unconfirmed"
        with self._database() as db:
            db.execute("""
                UPDATE pending_actions SET execution_status = ?, execution_result = ?
                WHERE session_id = ? AND action_id = ? AND execution_status = 'unconfirmed' AND execution_result IS NULL
                """, (status, result.content, session_id, result.call.id))

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db


def _tool_call(row: tuple[str, str, str]) -> ToolCall:
    action_id, tool_name, arguments = row
    return ToolCall(id=action_id, name=tool_name, arguments=json.loads(arguments))

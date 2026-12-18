import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from agent.domain.models import ActionOutcome, Decision, PendingActionRecord, ToolCall, ToolResult


class PendingActionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def pending(self, session_id: str) -> ToolCall | None:
        with self._database() as db:
            row = db.execute("""
                SELECT action_id, tool_name, arguments FROM pending_actions
                WHERE session_id = ? AND decision IS NULL
                """, (session_id,)).fetchone()
        return _tool_call(row[:]) if row else None

    def save(self, session_id: str, call: ToolCall, *, customer_id: str | None = None) -> bool:
        with self._database() as db:
            inserted = db.execute("""
                INSERT INTO pending_actions (session_id, action_id, tool_name, arguments, customer_id)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
                """, (session_id, call.id, call.name, json.dumps(call.arguments, ensure_ascii=False), customer_id))
            return inserted.rowcount == 1

    def decide(
        self, session_id: str, action_id: str, decision: Decision, *,
        advisor: str | None = None, reason: str | None = None,
    ) -> ToolCall | None:
        with self._database() as db, closing(db.execute("""
            UPDATE pending_actions
            SET decision = ?, decided_at = CURRENT_TIMESTAMP, advisor = ?, reason = ?,
                execution_status = CASE WHEN ? = 'approve' THEN 'unconfirmed' END
            WHERE session_id = ? AND action_id = ? AND decision IS NULL
            RETURNING action_id, tool_name, arguments
            """, (decision.value, advisor, reason, decision.value, session_id, action_id))) as updated:
            row = updated.fetchone()
        return _tool_call(row[:]) if row else None

    def outcome(self, session_id: str, action_id: str) -> ActionOutcome | None:
        record = self.get(session_id, action_id)
        if record is None or record.decision is None:
            return None
        return ActionOutcome(
            decision=record.decision, call=record.call, execution_status=record.execution_status,
            execution_result=record.execution_result,
        )

    def get(self, session_id: str, action_id: str) -> PendingActionRecord | None:
        with self._database() as db:
            row = db.execute("""
                SELECT * FROM pending_actions WHERE session_id = ? AND action_id = ?
                """, (session_id, action_id)).fetchone()
        return _record(row) if row else None

    def list_actions(self, *, attended: bool, limit: int, offset: int) -> list[PendingActionRecord]:
        with self._database() as db:
            rows = db.execute("""
                SELECT * FROM pending_actions
                WHERE (decision IS NOT NULL) = ?
                ORDER BY created_at DESC, session_id, action_id
                LIMIT ? OFFSET ?
                """, (attended, limit, offset)).fetchall()
        return [_record(row) for row in rows]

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
            db.row_factory = sqlite3.Row
            yield db


def _tool_call(row: tuple[str, str, str]) -> ToolCall:
    action_id, tool_name, arguments = row
    return ToolCall(id=action_id, name=tool_name, arguments=json.loads(arguments))


def _record(row: sqlite3.Row) -> PendingActionRecord:
    return PendingActionRecord(
        session_id=row["session_id"], call=_tool_call((row["action_id"], row["tool_name"], row["arguments"])),
        customer_id=row["customer_id"], created_at=_sqlite_date(row["created_at"]), decision=row["decision"],
        decided_at=_sqlite_date(row["decided_at"]) if row["decided_at"] else None,
        advisor=row["advisor"], reason=row["reason"], execution_status=row["execution_status"],
        execution_result=row["execution_result"],
    )


def _sqlite_date(value: str) -> datetime:
    date = datetime.fromisoformat(value)
    return date.replace(tzinfo=UTC) if date.tzinfo is None else date

"""Consultas SQLite del historial de movimientos del MCP local."""

import sqlite3
from contextlib import closing
from pathlib import Path

from bank_models import MerchantCharge, Transaction, TransactionDetails
from transaction_seed import demo_transactions

from agent.infrastructure.persistence.sqlite_pending_actions import migrate_pending_actions

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY NOT NULL,
    customer_id TEXT NOT NULL,
    operation_number TEXT NOT NULL UNIQUE,
    date TEXT NOT NULL,
    amount_minor INTEGER NOT NULL,
    currency TEXT NOT NULL,
    description TEXT NOT NULL,
    statement_code TEXT NOT NULL,
    merchant TEXT,
    service TEXT,
    category TEXT NOT NULL,
    channel TEXT NOT NULL,
    card_id TEXT,
    card_last4 TEXT
)
"""
SEED_INSERT = """
INSERT INTO transactions (
    id, customer_id, operation_number, date, amount_minor, currency, description,
    statement_code, merchant, service, category, channel, card_id, card_last4
) VALUES (
    :id, :customer_id, :operation_number, :date, :amount_minor, :currency, :description,
    :statement_code, :merchant, :service, :category, :channel, :card_id, :card_last4
)
ON CONFLICT DO NOTHING
"""


class TransactionStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            # Dos arranques simultáneos comparten una sola inicialización de los datos.
            db.execute("BEGIN IMMEDIATE")
            # El agente puede crear la tabla de pendientes antes de que arranque el MCP.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'transactions'").fetchone() is None:
                db.execute(SCHEMA)
                db.execute("CREATE INDEX IF NOT EXISTS transactions_by_customer_date ON transactions(customer_id, date, id)")
                db.execute("CREATE INDEX IF NOT EXISTS transactions_by_merchant ON transactions(customer_id, merchant, date, id)")
                db.executemany(SEED_INSERT, (
                    movement.model_dump(mode="json") | {"customer_id": customer_id, "amount_minor": round(movement.amount * 100)}
                    for customer_id, movement in demo_transactions()
                ))
            migrate_pending_actions(db)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def recent(self, customer_id: str, limit: int) -> list[Transaction]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT id, date, description, amount_minor / 100.0 AS amount, currency, card_id, channel
                   FROM transactions WHERE customer_id = ? ORDER BY date DESC, id LIMIT ?""",
                (customer_id, limit),
            )
            return [Transaction.model_validate(dict(row)) for row in rows]

    def find(self, customer_id: str, reference: str) -> TransactionDetails | None:
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT id, date, description, amount_minor / 100.0 AS amount, currency, card_id, channel,
                          operation_number, statement_code, merchant, service, category, card_last4
                   FROM transactions WHERE customer_id = ? AND (operation_number = ? OR id = ?)""",
                (customer_id, reference, reference),
            ).fetchone()
            return TransactionDetails.model_validate(dict(row)) if row else None

    def merchant_history(self, customer_id: str, anchor: TransactionDetails, limit: int) -> list[MerchantCharge]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT operation_number, date, amount_minor / 100.0 AS amount, currency, service
                   FROM transactions
                   WHERE customer_id = ? AND merchant = ? AND date <= ? AND amount_minor < 0
                   ORDER BY date DESC, id LIMIT ?""",
                (customer_id, anchor.merchant, anchor.date.isoformat(), limit),
            )
            return [MerchantCharge.model_validate(dict(row)) for row in rows]

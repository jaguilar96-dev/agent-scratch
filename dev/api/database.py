"""Creación y migración de la base SQLite del Banco Demo."""

import sqlite3
from contextlib import closing
from pathlib import Path

from agent.infrastructure.config.settings import BankSettings

from .transaction_seed import demo_transactions

TRANSACTIONS_SCHEMA = """
CREATE TABLE transactions (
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
INSERT_TRANSACTION = """
INSERT INTO transactions (
    id, customer_id, operation_number, date, amount_minor, currency, description,
    statement_code, merchant, service, category, channel, card_id, card_last4
) VALUES (
    :id, :customer_id, :operation_number, :date, :amount_minor, :currency, :description,
    :statement_code, :merchant, :service, :category, :channel, :card_id, :card_last4
)
"""
PENDING_ACTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_actions (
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
"""


def initialize_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        has_transactions = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'transactions'"
        ).fetchone()
        if not has_transactions:
            db.execute(TRANSACTIONS_SCHEMA)
            db.executemany(INSERT_TRANSACTION, (
                movement.model_dump(mode="json") | {"customer_id": customer_id, "amount_minor": round(movement.amount * 100)}
                for customer_id, movement in demo_transactions()
            ))
        db.execute("CREATE INDEX IF NOT EXISTS transactions_by_customer_date ON transactions(customer_id, date, id)")
        db.execute("CREATE INDEX IF NOT EXISTS transactions_by_merchant ON transactions(customer_id, merchant, date, id)")
        db.execute(PENDING_ACTIONS_SCHEMA)
        columns = {row[1] for row in db.execute("PRAGMA table_info(pending_actions)")}
        for column in ("customer_id", "advisor", "reason"):
            if column not in columns:
                db.execute(f"ALTER TABLE pending_actions ADD COLUMN {column} TEXT")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS pending_actions_by_session ON pending_actions(session_id) WHERE decision IS NULL")
        db.execute("""
            CREATE INDEX IF NOT EXISTS pending_actions_by_created_at
            ON pending_actions(created_at DESC, session_id, action_id)
            """)
        if db.execute("PRAGMA user_version").fetchone()[0] < 3:
            db.execute("PRAGMA user_version = 3")


if __name__ == "__main__":
    initialize_database(BankSettings().db_path)

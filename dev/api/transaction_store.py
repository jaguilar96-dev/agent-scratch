"""Consultas SQLite del historial de movimientos del Banco Demo."""

import sqlite3
from contextlib import closing
from pathlib import Path

from agent.infrastructure.bank.models import MerchantCharge, Transaction, TransactionDetails


class TransactionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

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

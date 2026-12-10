import pytest


@pytest.fixture(autouse=True)
def isolate_bank_database(monkeypatch, tmp_path):
    monkeypatch.setenv("BANK_DB_PATH", str(tmp_path / "bank.sqlite3"))

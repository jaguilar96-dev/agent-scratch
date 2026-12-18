import socket
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from agent.infrastructure.config.settings import BankSettings
from dev.api.bank_api import create_app


@pytest.fixture
def bank_api(monkeypatch, tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setenv("BANK_API_URL", url)
        monkeypatch.setenv("BANK_API_TOKEN", "bank-test-token")
        monkeypatch.setenv("BANK_DB_PATH", str(tmp_path / "bank.sqlite3"))
        settings = BankSettings(_env_file=None)
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 5
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started, "La API de pruebas no arrancó."
            yield settings
        finally:
            server.should_exit = True
            worker.join(timeout=5)
            assert not worker.is_alive(), "La API de pruebas no se detuvo."

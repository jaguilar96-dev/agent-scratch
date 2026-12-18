import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch


def helper():
    spec = importlib.util.spec_from_file_location(
        "secretos", Path(__file__).resolve().parents[1] / "configurar-secretos-demo.py")
    module = importlib.util.module_from_spec(spec)
    dotenv = ModuleType("dotenv")
    dotenv.dotenv_values = lambda *_, **__: {"IO_CLIENTES_TOKEN": "token-clientes", "AGENT_ADVISOR_TOKEN": "token-asesor"}
    with patch.dict(sys.modules, {"dotenv": dotenv}):
        spec.loader.exec_module(module)
    return module


class Secretos(unittest.TestCase):
    def test_revisar_no_envia(self):
        mod = helper()
        with patch.object(mod.subprocess, "check_output") as cli, contextlib.redirect_stdout(io.StringIO()):
            mod.main(".env", False)
        cli.assert_not_called()

    def test_crear_solo_faltantes_por_stdin(self):
        mod = helper()
        existing = json.dumps([{"name": "AGENT_ADVISOR_TOKEN"}]).encode()
        out = io.StringIO()
        with (patch.object(mod.subprocess, "check_output", return_value=existing),
              patch.object(mod.subprocess, "run") as send, contextlib.redirect_stdout(out)):
            mod.main(".env", True)
        self.assertEqual([call.args[0][3] for call in send.call_args_list], ["IO_CLIENTES_TOKEN", "BANK_API_TOKEN"])
        for call in send.call_args_list:
            value = call.kwargs["input"].decode()
            self.assertTrue(value)
            self.assertNotIn(value, call.args[0])
            self.assertNotIn(value, out.getvalue())

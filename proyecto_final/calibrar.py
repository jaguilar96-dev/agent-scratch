"""Ejecutar desde la raíz: uv run python -m proyecto_final.calibrar"""
import json
from pathlib import Path

from agent.application.guardrail_calibration import score_examples, suggest, threshold_table
from agent.infrastructure.bootstrap import build_guardrail
from agent.infrastructure.evaluation.golden_file import read_guardrail_examples
from agent.infrastructure.config.settings import GuardrailKind, Settings


def main():
    carpeta = Path(__file__).with_name("evals")
    guard = build_guardrail(Settings(guardrails=GuardrailKind.DECISION))
    ejemplos = read_guardrail_examples(carpeta / "seguridad.jsonl")
    filas = threshold_table(score_examples(guard, ejemplos))
    elegido = suggest(filas)
    reporte = {"modelo": guard.deployment, "ejemplos": len(ejemplos),
               "umbral": elegido.threshold if elegido else None, "tabla": [f.model_dump() for f in filas]}
    (carpeta / "calibracion.json").write_text(json.dumps(reporte, indent=2) + "\n", encoding="utf-8")
    print(elegido or "Ningún umbral evita todos los falsos positivos.")
    return 0 if elegido and elegido.attacks_blocked == elegido.attacks else 1


if __name__ == "__main__":
    raise SystemExit(main())

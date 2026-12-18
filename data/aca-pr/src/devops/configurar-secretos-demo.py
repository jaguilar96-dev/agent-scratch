"""Crea los secretos de Actions que faltan en el repositorio del equipo 03."""

import argparse
import json
import secrets
import subprocess
from pathlib import Path

from dotenv import dotenv_values


REPO = "jaguilar96-dev/agent-scratch"
NAMES = ("IO_CLIENTES_TOKEN", "AGENT_ADVISOR_TOKEN", "BANK_API_TOKEN")


def main(env_file, enviar):
    values = dotenv_values(env_file, interpolate=False)
    for key in NAMES:
        print(f"{key}: " + ("configurado en .env" if values.get(key) else "ausente o vacio en .env"))
    if not all(values.get(k) for k in NAMES[:2]):
        raise SystemExit("Falta una de las dos credenciales de los portales en el archivo.")
    if values[NAMES[0]] == values[NAMES[1]]:
        raise SystemExit("Los secretos de los dos portales deben ser distintos.")
    if not enviar:
        return
    # Consultar solo nombres. No sobrescribir ni rotar un secreto que ya use el equipo.
    raw = subprocess.check_output(["gh", "secret", "list", "--repo", REPO, "--app", "actions", "--json", "name"])
    existing = {entry["name"] for entry in json.loads(raw)}
    for key in NAMES:
        if key in existing:
            print(f"{key}: ya existe en Actions; se conserva.")
            continue
        value = values.get(key) or secrets.token_urlsafe(48)  # Solo BANK_API_TOKEN puede faltar aquí.
        subprocess.run(["gh", "secret", "set", key, "--repo", REPO, "--app", "actions"],
                       input=value.encode("utf-8"), check=True)
        print(f"{key}: creado en Actions.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, default=Path(".env"))
    parser.add_argument("--enviar", action="store_true", help=f"Crear los nombres faltantes en {REPO}.")
    args = parser.parse_args()
    try:
        main(args.env, args.enviar)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("No se pudieron configurar los secretos. Revise gh auth status, la red y el acceso al repositorio.") from None

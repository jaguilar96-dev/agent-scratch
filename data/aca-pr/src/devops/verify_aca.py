"""Espera la revisión con tráfico. Un reintento con los mismos digests también es válido."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def az(args, query):
    result = subprocess.run(
        ["az", "containerapp", *args, "--only-show-errors", "--query", query, "-o", "json"],
        stdout=subprocess.PIPE, text=True, check=True, timeout=60,
    )
    return json.loads(result.stdout)


def full_traffic(app, target):
    if not app.get("ingress") or not target or app["ready"] != target:
        return False
    rules = app["ingress"].get("traffic") or []
    if not rules:
        return app.get("mode") == "Single"
    weight = sum((r.get("weight") or 0) for r in rules
                 if r.get("revisionName") == target or (r.get("latestRevision") and app["latest"] == target))
    return weight == 100 and sum((r.get("weight") or 0) for r in rules) == 100


def verify_once(group, name, images, cli=az):
    flags = ["-g", group, "-n", name]
    app = cli(["show", *flags], "properties.{state:provisioningState,latest:latestRevisionName,"
              "ready:latestReadyRevisionName,mode:configuration.activeRevisionsMode,"
              "ingress:configuration.ingress.{port:targetPort,traffic:traffic}}")
    target = app.get("latest")
    if app.get("state") in {"Failed", "Canceled"}:
        raise ValueError(f"Azure rechazó la actualización de {name}: {app['state']}.")
    if app.get("state") != "Succeeded" or not target:
        return False, f"{name}: actualización {app.get('state')}."

    rev = cli(["revision", "show", *flags, "--revision", target],
              "properties.{active:active,health:healthState,running:runningState,"
              "containers:template.containers[].{name:name,image:image}}")
    aliases = {"agent": "agent", "agent-chat": "agent", "bank-api": "bank-api", "bank-mcp": "bank-mcp"}
    actual = [c for c in (rev.get("containers") or []) if c["name"] in aliases]
    if len(actual) != 3 or {aliases[c["name"]]: c["image"] for c in actual} != images:
        return False, f"{target}: aún no contiene los tres digests del manifiesto."
    if rev.get("health") == "Unhealthy" and "Failed" in str(rev.get("running")):
        raise ValueError(f"{target}: revisión fallida. Revisar los logs de los tres contenedores.")
    if not rev.get("active") or rev.get("health") != "Healthy" or not str(rev.get("running")).startswith("Running"):
        return False, f"{target}: estado {rev.get('health')}, ejecución {rev.get('running')}."
    if (app.get("ingress") or {}).get("port") != 8000 or not full_traffic(app, target):
        return False, f"{target}: aún no recibe el 100 % del tráfico en el ingress del puerto 8000."
    replicas = cli(["replica", "list", *flags, "--revision", target],
                   "[].{containers:properties.containers[].{name:name,ready:ready}}")
    expected_names = {c["name"] for c in actual}
    if not any(expected_names <= {c["name"] for c in (replica.get("containers") or []) if c.get("ready")}
               for replica in replicas):
        return False, f"{target}: faltan contenedores listos en la réplica."
    return True, f"{target}: tres digests verificados, réplica lista, tráfico 100 %."


def main(path):
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    group, name, images = manifest["resource_group"], manifest["container_app"], manifest["images"]
    if (group, name) != (os.environ["RESOURCE_GROUP"], os.environ["CONTAINER_APP"]):
        raise ValueError("El manifiesto no corresponde al destino configurado en el workflow.")
    if set(images) != {"agent", "bank-mcp", "bank-api"} or not all(
        re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", img) for img in images.values()
    ):
        raise ValueError("El manifiesto debe contener tres referencias inmutables.")
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            done, status = verify_once(group, name, images)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            done, status = False, "Azure CLI no pudo consultar la revisión. Se reintentará."
        print(status, flush=True)
        if done:
            return
        time.sleep(10)
    raise ValueError(f"Se agotó el plazo para verificar {name}. Revisar revisiones, tráfico y logs.")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (ValueError, KeyError, OSError) as exc:
        sys.exit(str(exc))

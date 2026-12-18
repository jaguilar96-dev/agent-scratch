"""Imprime el target, tag por contenido y digest inicial disponible de cada imagen.

Entradas de cada tag: objetos Git usados por COPY, definición de build, DOMAIN
y nombre del target. GIT_SHA solo describe el commit que construyó el binario.
La base python y uv se declaran en el Dockerfile; cambiar esa definición también
invalida los tags. Una actualización externa de un tag base mutable no se detecta.
"""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


COMMON = (
    "devops/Dockerfile", "devops/Dockerfile.dockerignore", ".dockerignore",
    "src", "pyproject.toml", "uv.lock", "README.md",
)
TARGETS = {
    "agent": ("runtime", ()),
    "bank-mcp": ("mock-mcp", ("dev/mcp",)),
    "bank-api": ("bank-api", ("dev/api",)),
}
BASELINE_COMMIT = "1480b0f9f6849152ea112f624ceb484b1d8c4b15"
BASELINE_PREFIX = "acrworkshopjsu3.azurecr.io/team-03"


def fingerprint(ref, target, paths, domain):
    # Incluye modos, nombres y blobs de la revisión; también detecta archivos eliminados.
    tree = subprocess.check_output(["git", "ls-tree", "-rz", "--full-tree", ref, "--", *COMMON, *paths])
    header = f"docker-inputs-v1\0{domain}\0{target}\0".encode()
    return "inputs-" + hashlib.sha256(header + tree).hexdigest()


def baseline_images(baseline, registry_prefix, domain):
    if baseline is None or (registry_prefix, domain) != (BASELINE_PREFIX, "fraud"):
        return {}
    manifest = json.loads(Path(baseline).read_text(encoding="utf-8"))
    if (manifest["git_sha"], manifest["resource_group"], manifest["container_app"]) != (
        BASELINE_COMMIT, "rg-team-03", "ca-agent-chat-03",
    ):
        raise ValueError("El manifiesto inicial no corresponde al run 79 del equipo 03.")
    for image in TARGETS:
        if not re.fullmatch(re.escape(f"{registry_prefix}/{image}@sha256:") + "[0-9a-f]{64}", manifest["images"][image]):
            raise ValueError(f"Referencia inicial incorrecta para {image}.")
    available = subprocess.run(
        ["git", "cat-file", "-e", f"{BASELINE_COMMIT}^{{commit}}"], stderr=subprocess.DEVNULL,
    ).returncode == 0
    return manifest["images"] if available else {}


def select_images(registry_prefix, domain, baseline=None):
    initial = baseline_images(baseline, registry_prefix, domain)
    result = {}
    for image, (target, paths) in TARGETS.items():
        tag = fingerprint("HEAD", target, paths, domain)
        unchanged = image in initial and tag == fingerprint(BASELINE_COMMIT, target, paths, domain)
        result[image] = {"target": target, "tag": tag, "fallback": initial[image] if unchanged else None}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry-prefix", required=True)
    parser.add_argument("--domain", required=True, choices=("fraud", "fees", "cards", "loans", "support"))
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    print(json.dumps(select_images(args.registry_prefix, args.domain, args.baseline)))

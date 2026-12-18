"""Prueba juntas las tres imágenes y publica únicamente las que faltan en ACR."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


NAMES = ("agent", "bank-mcp", "bank-api")


def tags(registry, repo):
    cmd = ["az", "acr", "repository", "show-tags", "-n", registry,
           "--repository", repo, "--detail", "--only-show-errors", "-o", "json"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        # Un repositorio nuevo no tiene tags. Un error de permisos o de red debe detener el despliegue.
        missing = (r"\bNAME_UNKNOWN\b|repository (?:name )?(?:unknown|not known to registry)"
                   rf"|repository [\"']{re.escape(repo)}[\"'] is not found\b")
        if re.search(missing, result.stderr, re.I):
            return {}
        raise RuntimeError(result.stderr.strip() or f"No se pudo consultar {repo}")
    return {entry["name"]: entry["digest"] for entry in json.loads(result.stdout)}


def publish(selection, prefix, domain, sha):
    host, team = prefix.split("/", 1)
    registry = host.split(".")[0]
    refs, build = {}, {}
    for name in NAMES:
        repo = f"{team}/{name}"
        full = f"{host}/{repo}"
        tag = selection[name]["tag"]
        existing = tags(registry, repo)
        digest = existing.get(tag)
        if not digest and selection[name]["fallback"]:
            initial = selection[name]["fallback"].split("@")[1]
            if initial in existing.values():
                digest = initial
        if digest:
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError(f"Digest no válido en {repo}")
            refs[name] = f"{full}@{digest}"
            print(f"Reutilizar {refs[name]}", flush=True)
            subprocess.run(["docker", "pull", refs[name]], check=True)
        else:
            refs[name] = f"{full}:{tag}"
            build[name] = (repo, full)
            print(f"Construir {name} ({tag})", flush=True)
            subprocess.run(["docker", "build", "-f", "devops/Dockerfile",
                            "--target", selection[name]["target"], "--build-arg", f"DOMAIN={domain}",
                            "--build-arg", f"GIT_SHA={sha}", "-t", refs[name], "."], check=True)

    subprocess.run(["bash", "devops/check-images.sh", *(refs[name] for name in NAMES)], check=True)
    for name, (repo, full) in build.items():
        content_ref = refs[name]
        # Se publica el tag por contenido al final. Así los reintentos solo reutilizan imágenes ya probadas.
        subprocess.run(["docker", "tag", content_ref, f"{full}:{sha}"], check=True)
        subprocess.run(["docker", "push", f"{full}:{sha}"], check=True)
        subprocess.run(["docker", "push", content_ref], check=True)
        digest = subprocess.check_output(
            ["az", "acr", "repository", "show", "-n", registry, "--image", f"{repo}:{selection[name]['tag']}",
             "--query", "digest", "--only-show-errors", "-o", "tsv"], text=True).strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError(f"ACR no devolvió el digest publicado de {name}")
        refs[name] = f"{full}@{digest}"
    return refs


if __name__ == "__main__":
    images = publish(json.loads(Path(sys.argv[1]).read_text()), os.environ["ACR_TEAM_PREFIX"],
                     os.environ["DOMAIN"], os.environ["GITHUB_SHA"])
    manifest = {"git_sha": os.environ["GITHUB_SHA"], "resource_group": os.environ["RESOURCE_GROUP"],
                "container_app": os.environ["CONTAINER_APP"], "images": images}
    Path("container-app-images.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for name, image in images.items():
        print(f"{name} -> {image}")

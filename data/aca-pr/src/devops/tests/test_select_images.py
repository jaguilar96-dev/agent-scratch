"""Verifica la selección de imágenes con un historial Git temporal, sin usar el ACR."""

from contextlib import chdir
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HELPER = Path(__file__).resolve().parents[1] / "select-images.py"
REGISTRY_PREFIX = "acrworkshopjsu3.azurecr.io/team-03"
TARGETS = {"agent": "runtime", "bank-mcp": "mock-mcp", "bank-api": "bank-api"}
SPEC = importlib.util.spec_from_file_location("select_images", HELPER)
HELPER_MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER_MODULE)


class SelectImagesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.git("init", "-q")
        for path in (
            "devops/Dockerfile", "devops/Dockerfile.dockerignore", "pyproject.toml", "uv.lock",
            "README.md", "src/agent/main.py", "dev/api/bank_api.py", "dev/mcp/mock_mcp.py",
        ):
            self.write(path, "original\n")
        self.commit()

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.com", *args],
            cwd=self.repo, env=self.env, check=True, capture_output=True,
        ).stdout.decode().strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def select(self, domain="fraud"):
        stdout = subprocess.check_output(
            [sys.executable, str(HELPER), "--registry-prefix", REGISTRY_PREFIX, "--domain", domain],
            cwd=self.repo, env=self.env,
        )
        return json.loads(stdout)

    def test_three_targets_with_deterministic_tags(self):
        selection = self.select()
        self.assertEqual(selection, self.select())
        self.assertEqual({name: entry["target"] for name, entry in selection.items()}, TARGETS)
        for entry in selection.values():
            self.assertRegex(entry["tag"], r"^inputs-[0-9a-f]+$")
            self.assertIsNone(entry["fallback"])

    def test_changed_paths_select_only_affected_images(self):
        previous = self.select()
        for path, affected in (
            ("docs/operacion.md", set()),
            ("dev/api/bank_api.py", {"bank-api"}),
            ("dev/mcp/mock_mcp.py", {"bank-mcp"}),
            ("src/agent/main.py", set(TARGETS)),
            ("pyproject.toml", set(TARGETS)),
            ("uv.lock", set(TARGETS)),
            ("README.md", set(TARGETS)),
            ("devops/Dockerfile", set(TARGETS)),
            ("devops/Dockerfile.dockerignore", set(TARGETS)),
        ):
            with self.subTest(path=path):
                self.write(path, "changed\n")
                self.commit()
                current = self.select()
                self.assertEqual({n for n in TARGETS if current[n]["tag"] != previous[n]["tag"]}, affected)
                previous = current

    def test_removing_bank_api_file_changes_only_its_image(self):
        before = self.select()
        (self.repo / "dev/api/bank_api.py").unlink()
        self.commit()
        after = self.select()
        self.assertEqual({n for n in TARGETS if after[n]["tag"] != before[n]["tag"]}, {"bank-api"})

    def test_domain_is_a_build_input_for_all_images(self):
        fraud, fees = self.select(), self.select("fees")
        self.assertTrue(all(fraud[n]["tag"] != fees[n]["tag"] for n in TARGETS))

    def baseline(self, revision):
        return {
            "git_sha": revision, "resource_group": "rg-team-03", "container_app": "ca-agent-chat-03",
            "images": {name: f"{REGISTRY_PREFIX}/{name}@sha256:{'1' * 64}" for name in TARGETS},
        }

    def test_bootstrap_reuses_only_images_with_matching_content(self):
        commit = self.git("rev-parse", "HEAD")
        manifest = self.baseline(commit)
        self.write("release.json", json.dumps(manifest))
        with chdir(self.repo), patch.object(HELPER_MODULE, "BASELINE_COMMIT", commit):
            def fallbacks(domain):
                selection = HELPER_MODULE.select_images(REGISTRY_PREFIX, domain, "release.json")
                return {n: x["fallback"] for n, x in selection.items() if x["fallback"]}

            self.assertEqual(fallbacks("fraud"), manifest["images"])
            self.assertEqual(fallbacks("fees"), {})
            self.write("dev/mcp/mock_mcp.py", "nuevo\n")
            self.commit()
            self.assertEqual(fallbacks("fraud"), {k: v for k, v in manifest["images"].items() if k != "bank-mcp"})

    def test_missing_bootstrap_commit_builds_without_historical_references(self):
        commit = "f" * 40
        self.write("release.json", json.dumps(self.baseline(commit)))
        with chdir(self.repo), patch.object(HELPER_MODULE, "BASELINE_COMMIT", commit):
            selection = HELPER_MODULE.select_images(REGISTRY_PREFIX, "fraud", "release.json")
        self.assertTrue(all(x["fallback"] is None for x in selection.values()))

    def test_foreign_image_digest_rejected(self):
        commit = self.git("rev-parse", "HEAD")
        manifest = self.baseline(commit)
        manifest["images"]["agent"] = manifest["images"]["agent"].replace("/team-03/", "/team-02/")
        self.write("release.json", json.dumps(manifest))
        with chdir(self.repo), patch.object(HELPER_MODULE, "BASELINE_COMMIT", commit):
            with self.assertRaises(ValueError):
                HELPER_MODULE.select_images(REGISTRY_PREFIX, "fraud", "release.json")


if __name__ == "__main__":
    unittest.main()

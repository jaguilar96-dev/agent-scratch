"""Simula ACR y Docker. Ninguna prueba publica imágenes ni usa Azure."""

import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("publish_images", Path(__file__).resolve().parents[1] / "publish-images.py")
PUBLISH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PUBLISH)
PREFIX = "acrworkshopjsu3.azurecr.io/team-03"
SHA = "b" * 40
OLD_SHA = "1480b0f9f6849152ea112f624ceb484b1d8c4b15"
TARGETS = {"agent": "runtime", "bank-mcp": "mock-mcp", "bank-api": "bank-api"}


class PublishImagesTest(unittest.TestCase):
    def setUp(self):
        self.digests = {name: "sha256:" + str(i) * 64 for i, name in enumerate(TARGETS, 1)}
        self.refs = {name: f"{PREFIX}/{name}@{digest}" for name, digest in self.digests.items()}
        self.selection = {
            name: {"target": target, "tag": f"inputs-{name}", "fallback": self.refs[name]}
            for name, target in TARGETS.items()
        }
        self.known = {name: [{"name": OLD_SHA, "digest": digest}] for name, digest in self.digests.items()}
        self.commands = []
        self.acr_error = None
        self.smoke_error = False
        self.run = self.enter_patch("run", side_effect=self.fake_run)
        self.resolve = self.enter_patch("check_output", return_value="sha256:" + "a" * 64 + "\n")

    def enter_patch(self, func, **kw):
        patcher = patch.object(PUBLISH.subprocess, func, **kw)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def fake_run(self, argv, **kw):
        self.commands.append(argv)
        if argv[:4] == ["az", "acr", "repository", "show-tags"]:
            repo = argv[argv.index("--repository") + 1]
            if self.acr_error:
                return subprocess.CompletedProcess(argv, 1, "", self.acr_error)
            rows = self.known[repo.split("/")[-1]]
            return subprocess.CompletedProcess(argv, 0, json.dumps(rows), "")
        if argv[:2] == ["bash", "devops/check-images.sh"] and self.smoke_error:
            raise subprocess.CalledProcessError(1, argv)
        self.assertTrue(kw.get("check"), argv)
        return subprocess.CompletedProcess(argv, 0)

    def publish(self):
        return PUBLISH.publish(self.selection, PREFIX, "fraud", SHA)

    def calls(self, *start):
        return [argv for argv in self.commands if argv[:len(start)] == list(start)]

    def test_run79_reused_by_digest_without_build_or_push(self):
        self.assertEqual(self.publish(), self.refs)
        self.assertEqual(self.calls("docker", "pull"), [["docker", "pull", ref] for ref in self.refs.values()])
        self.assertFalse(self.calls("docker", "build"))
        self.assertFalse(self.calls("docker", "push"))
        self.assertEqual(self.calls("bash"), [["bash", "devops/check-images.sh", *self.refs.values()]])
        self.resolve.assert_not_called()

    def test_only_changed_image_is_published_after_group_smoke_test(self):
        self.selection["bank-api"]["fallback"] = None
        # La imagen del agente ya tiene tag de contenido; el MCP solo tiene el tag del run 79.
        self.known["agent"][0]["name"] = self.selection["agent"]["tag"]
        refs = self.publish()
        built_tag = f"{PREFIX}/bank-api:inputs-bank-api"
        builds = self.calls("docker", "build")
        self.assertEqual(len(builds), 1)
        self.assertEqual(builds[0][builds[0].index("--target") + 1], "bank-api")
        self.assertEqual(builds[0][builds[0].index("-t") + 1], built_tag)
        smoke = ["bash", "devops/check-images.sh", self.refs["agent"], self.refs["bank-mcp"], built_tag]
        self.assertEqual(self.calls("bash"), [smoke])
        pushes = self.calls("docker", "push")
        self.assertEqual([cmd[-1] for cmd in pushes], [f"{PREFIX}/bank-api:{SHA}", built_tag])
        self.assertTrue(all(self.commands.index(smoke) < self.commands.index(cmd) for cmd in pushes))
        self.assertEqual(refs, {**self.refs, "bank-api": f"{PREFIX}/bank-api@sha256:" + "a" * 64})
        query = self.resolve.call_args.args[0]
        self.assertEqual(query[query.index("--image") + 1], "team-03/bank-api:inputs-bank-api")

    def test_failed_smoke_never_pushes(self):
        self.smoke_error = True
        self.known["bank-api"] = []
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish()
        self.assertEqual(len(self.calls("docker", "build")), 1)
        self.assertFalse(self.calls("docker", "tag"))
        self.assertFalse(self.calls("docker", "push"))
        self.resolve.assert_not_called()

    def test_acr_failures_are_not_missing_images(self):
        for error in [
            "ERROR: UNAUTHORIZED", "ERROR: repository access denied", "temporary failure in name resolution",
            'ERROR: repository "team-99/agent" is not found.', "ERROR: The requested data does not exist.",
        ]:
            with self.subTest(error=error):
                self.acr_error = error
                self.commands.clear()
                with self.assertRaises(RuntimeError):
                    self.publish()
                self.assertFalse(self.calls("docker"))
                self.assertFalse(self.calls("bash"))

    def test_new_repository_can_be_built(self):
        for error in [
            "NAME_UNKNOWN", "ERROR: repository name not known to registry.",
            'ERROR: 2026-12-10T03:01:00 Error: repository "team-03/agent" is not found.',
        ]:
            with self.subTest(error=error):
                self.acr_error = error
                self.assertEqual(PUBLISH.tags("acrworkshopjsu3", "team-03/agent"), {})


if __name__ == "__main__":
    unittest.main()

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock


DEVOPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEVOPS))
from verify_aca import verify_once  # noqa: E402


IMAGES = {role: f"acr/team-03/{role}@sha256:{digit * 64}"
          for role, digit in zip(("agent", "bank-mcp", "bank-api"), "123")}


class VerifyRevisionTest(unittest.TestCase):
    def setUp(self):
        self.app = {"ready": "app--r", "latest": "app--r", "state": "Succeeded", "mode": "Single",
                    "ingress": {"port": 8000, "traffic": [{"weight": 100, "latestRevision": True}]}}
        self.containers = [{"name": "agent-chat" if name == "agent" else name, "image": image}
                           for name, image in IMAGES.items()]
        self.rev = {"active": True, "health": "Healthy", "running": "RunningAtMaxScale", "containers": self.containers}
        self.replicas = [{"containers": [{"name": c["name"], "ready": True} for c in self.containers]}]

    def check(self):
        cli = Mock(side_effect=[self.app, self.rev, self.replicas])
        return verify_once("rg", "app", IMAGES, cli)[0]

    def test_healthy_current_revision_even_on_rerun(self):
        self.assertTrue(self.check())
        self.app["mode"] = "Multiple"
        self.app["ingress"]["traffic"] = [{"weight": 100, "revisionName": "app--r"}]
        self.assertTrue(self.check())

    def test_single_revision_without_explicit_weights(self):
        self.app["ingress"]["traffic"] = []
        self.assertTrue(self.check())

    def test_partial_or_unconfirmed_traffic(self):
        self.app["ingress"]["traffic"] = [{"weight": 90, "latestRevision": True}, {"weight": 10, "revisionName": "old"}]
        self.assertFalse(self.check())
        self.app["ingress"]["traffic"] = []
        self.app["mode"] = "Multiple"
        self.assertFalse(self.check())

    def test_waits_for_expected_images_health_and_replica(self):
        for state, key, bad in [(self.app, "ready", "old"), (self.rev, "health", "None"),
                                (self.containers[0], "image", "acr/agent:old"),
                                (self.replicas[0]["containers"][1], "ready", False)]:
            with self.subTest(key=key):
                original = state[key]
                state[key] = bad
                self.assertFalse(self.check())
                state[key] = original


@unittest.skipUnless(shutil.which("jq"), "requiere jq")
class TemplateTest(unittest.TestCase):
    def render(self, containers):
        current = {"properties": {"configuration": {"secrets": [{"name": "do-not-copy"}]},
                                  "template": {"containers": containers, "volumes": [{"name": "data"}]}}}
        args = ["jq", "--arg", "agent_image", IMAGES["agent"], "--arg", "mcp_image", IMAGES["bank-mcp"],
                "--arg", "api_image", IMAGES["bank-api"], "-f", str(DEVOPS / "aca-template.jq")]
        proc = subprocess.run(args, input=json.dumps(current), capture_output=True, text=True, check=True)
        properties = json.loads(proc.stdout)["properties"]
        self.assertEqual(set(properties), {"template"})
        return properties["template"]

    def test_upgrade_and_idempotent_render(self):
        settings = [{"name": "FOUNDRY_ENDPOINT", "value": "https://example.invalid"},
                    {"name": "TELEMETRY", "secretRef": "telemetry"}]
        agent = {"name": "agent-chat", "image": "old", "resources": {"cpu": 1, "memory": "2Gi"},
                 "env": settings + [{"name": "MCP_SCOPE", "value": "old"}],
                 "volumeMounts": [{"volumeName": "data", "mountPath": "/data"}],
                 "probes": [{"type": "Liveness", "tcpSocket": {"port": 8000}}]}
        extra = {"name": "metrics", "image": "metrics", "resources": {"cpu": 0.25, "memory": "0.5Gi"}}
        template = self.render([agent, extra])
        self.assertEqual(template["scale"], {"minReplicas": 1, "maxReplicas": 1})
        self.assertEqual(set(template), {"containers", "scale"})
        containers = {c["name"]: c for c in template["containers"]}
        self.assertEqual(set(containers), {"agent-chat", "metrics", "bank-api", "bank-mcp"})
        self.assertEqual(containers["metrics"], extra)
        updated = containers["agent-chat"]
        self.assertEqual(updated["resources"], agent["resources"])
        self.assertEqual(updated["volumeMounts"], agent["volumeMounts"])
        self.assertEqual(updated["probes"][0], agent["probes"][0])
        self.assertEqual(updated["image"], IMAGES["agent"])
        self.assertEqual(updated["env"][:2], settings)
        self.assertIn({"name": "MCP_SCOPE", "value": ""}, updated["env"])
        for role in ("agent-chat", "bank-api", "bank-mcp"):
            self.assertIn({"name": "BANK_API_TOKEN", "secretRef": "bank-api-token"}, containers[role]["env"])
        self.assertEqual(template, self.render(template["containers"]))

    def test_unknown_or_ambiguous_agent_is_not_replaced(self):
        for names in (["metrics"], ["agent", "agent-chat"]):
            with self.subTest(names=names), self.assertRaises(subprocess.CalledProcessError):
                self.render([{"name": name} for name in names])


if __name__ == "__main__":
    unittest.main()

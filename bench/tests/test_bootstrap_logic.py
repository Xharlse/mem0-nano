import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import deploy


def env(**over):
    base = dict(
        profile="standalone",
        auth_mode="bootstrap",
        bootstrap_allowed=True,
        network_mode="local",
        default_user="me",
    )
    base.update(over)
    return deploy.DeployEnv(**base)


def reason(**over):
    kwargs = dict(
        has_token=False,
        memory_count=0,
        client_ip="127.0.0.1",
        host_header="localhost:8000",
        headers={},
    )
    kwargs.update(over)
    deploy_env = kwargs.pop("deploy", env())
    return deploy.bootstrap_unavailable_reason(deploy_env, **kwargs)


class TestBootstrapGuards(unittest.TestCase):
    def test_fresh_standalone_is_eligible(self):
        self.assertIsNone(reason())

    def test_docker_bridge_source_is_eligible(self):
        # Published loopback ports present the bridge gateway as the source.
        self.assertIsNone(reason(client_ip="172.17.0.1"))

    def test_token_already_set_blocks(self):
        self.assertEqual(reason(has_token=True), "auth_already_enabled")

    def test_production_profile_never_bootstraps(self):
        self.assertEqual(
            reason(deploy=env(profile="production", auth_mode="required", bootstrap_allowed=False)),
            "profile_not_standalone",
        )

    def test_non_local_network_blocks(self):
        self.assertEqual(reason(deploy=env(network_mode="tailscale")), "network_not_local")

    def test_proxy_headers_block(self):
        self.assertEqual(reason(headers={"X-Forwarded-For": "203.0.113.9"}), "proxied_request")
        self.assertEqual(reason(headers={"Tailscale-User-Login": "a@b"}), "proxied_request")

    def test_remote_host_blocks(self):
        self.assertEqual(reason(host_header="myserver.example.ts.net:8443"), "host_not_local")

    def test_public_client_ip_blocks(self):
        self.assertEqual(reason(client_ip="8.8.8.8"), "not_loopback")

    def test_existing_memories_block(self):
        self.assertEqual(reason(memory_count=3), "memories_exist")

    def test_unknown_memory_count_blocks(self):
        self.assertEqual(reason(memory_count=None), "memory_count_unknown")

    def test_validate_required_without_token_fails(self):
        errors = deploy.validate_deploy_env(env(auth_mode="required", bootstrap_allowed=False), False)
        self.assertTrue(any("required" in e for e in errors))

    def test_validate_production_without_token_fails(self):
        errors = deploy.validate_deploy_env(
            env(profile="production", auth_mode="required", bootstrap_allowed=False), False
        )
        self.assertTrue(errors)

    def test_validate_standalone_bootstrap_without_token_ok(self):
        self.assertEqual(deploy.validate_deploy_env(env(), False), [])

    def test_load_token_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "auth_token"
            self.assertEqual(deploy.load_token_file(str(path)), "")
            path.write_text("abc123\n", encoding="utf-8")
            self.assertEqual(deploy.load_token_file(str(path)), "abc123")
            self.assertEqual(deploy.load_token_file(""), "")


if __name__ == "__main__":
    unittest.main()

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "scripts" / "config.py"


def toml(profile="standalone", data_dir="mem0_data-standalone", user="me",
         mode="local", bind="127.0.0.1", port=8000, ts_port=8443,
         auth="bootstrap", secret="", bootstrap="true"):
    return f"""
[deployment]
profile = "{profile}"
data_dir = "{data_dir}"
default_user = "{user}"

[network]
mode = "{mode}"
bind_host = "{bind}"
port = {port}
tailscale_port = {ts_port}
lan_cidr = ""

[auth]
mode = "{auth}"
secret_file = "{secret}"
bootstrap_allowed = {bootstrap}
"""


def run_config(root: Path, command: str):
    return subprocess.run(
        [sys.executable, str(CONFIG), command, "--root", str(root)],
        capture_output=True, text=True, timeout=60, check=False,
    )


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text, name="mem0-nano.toml"):
        (self.root / name).write_text(text, encoding="utf-8")

    def test_standalone_apply_writes_managed_block_and_preserves_env(self):
        self.write(toml())
        (self.root / ".env").write_text("EXTRACT_MODE=own\nMEM0_API_KEY=\n", encoding="utf-8")
        proc = run_config(self.root, "apply")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        env_text = (self.root / ".env").read_text(encoding="utf-8")
        self.assertIn("EXTRACT_MODE=own", env_text)
        self.assertIn("DEPLOY_PROFILE=standalone", env_text)
        self.assertIn("MEM0_DATA_DIR=mem0_data-standalone", env_text)
        self.assertIn("MEM0_DEFAULT_USER=me", env_text)
        self.assertIn("MEM0_AUTH_MODE=bootstrap", env_text)
        self.assertEqual(env_text.count("BEGIN mem0-nano managed config"), 1)
        # Idempotent: a second apply does not duplicate the block.
        proc2 = run_config(self.root, "apply")
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        env_text2 = (self.root / ".env").read_text(encoding="utf-8")
        self.assertEqual(env_text2, env_text)

    def test_production_token_from_secret_file(self):
        secret = self.root / "secret-key"
        secret.write_text("prod-token-123\n", encoding="utf-8")
        secret.chmod(0o600)
        self.write(toml(profile="production", data_dir="mem0_data", user="me",
                        mode="tailscale", auth="required", bootstrap="false",
                        secret=str(secret)))
        proc = run_config(self.root, "apply")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        env_text = (self.root / ".env").read_text(encoding="utf-8")
        self.assertIn("MEM0_API_KEY=prod-token-123", env_text)
        self.assertIn("MEM0_NETWORK_MODE=tailscale", env_text)

    def test_production_migrates_env_token_to_secret_file(self):
        secret = self.root / "subdir" / "secret-key"
        self.write(toml(profile="production", data_dir="mem0_data", user="me",
                        mode="tailscale", auth="required", bootstrap="false",
                        secret=str(secret)))
        (self.root / ".env").write_text("MEM0_API_KEY=existing-token\nEXTRACT_MODE=own\n", encoding="utf-8")
        proc = run_config(self.root, "apply")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(secret.is_file())
        self.assertEqual(secret.read_text(encoding="utf-8").strip(), "existing-token")
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)

    def test_production_without_token_fails(self):
        self.write(toml(profile="production", data_dir="mem0_data", user="me",
                        mode="local", auth="required", bootstrap="false",
                        secret=str(self.root / "missing")))
        proc = run_config(self.root, "check")
        self.assertNotEqual(proc.returncode, 0)

    def test_lan_requires_required_auth(self):
        self.write(toml(mode="lan", bind="0.0.0.0", auth="bootstrap", bootstrap="true"))
        proc = run_config(self.root, "check")
        self.assertNotEqual(proc.returncode, 0)

    def test_bootstrap_only_for_local_standalone(self):
        self.write(toml(mode="tailscale", auth="bootstrap", bootstrap="true"))
        proc = run_config(self.root, "check")
        self.assertNotEqual(proc.returncode, 0)

    def test_tailscale_port_443_rejected(self):
        self.write(toml(mode="tailscale", auth="required", bootstrap="false", ts_port=443))
        proc = run_config(self.root, "check")
        self.assertNotEqual(proc.returncode, 0)

    def test_overlay_overrides_base(self):
        self.write(toml())
        self.write(toml(profile="production", data_dir="mem0_data", user="someone",
                        mode="local", auth="required", bootstrap="false",
                        secret=str(self.root / "k")), name="mem0-nano.local.toml")
        (self.root / "k").write_text("overlay-token\n", encoding="utf-8")
        proc = run_config(self.root, "show")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        shown = json.loads(proc.stdout)
        self.assertEqual(shown["deployment"]["profile"], "production")
        self.assertEqual(shown["deployment"]["data_dir"], "mem0_data")
        self.assertEqual(shown["deployment"]["default_user"], "someone")
        self.assertTrue(shown["token_present"])


if __name__ == "__main__":
    unittest.main()

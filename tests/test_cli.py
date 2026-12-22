"""Test the CLI and the stdio boundary in a disposable local home."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from labbaton import config


class CLITest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lb-", dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {
            "HOME": str(self.root),
            "LABBATON_HOME": str(self.root / "state"),
            "PATH": "/usr/bin:/bin",
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.cmd = [sys.executable, "-m", "labbaton"]

    def invoke(self, *args, ok=True):
        p = subprocess.run(
            [*self.cmd, *args], env=self.env, text=True, capture_output=True, timeout=10
        )
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        return p.stderr

    def test_isolated_initialization(self):
        path = Path(self.invoke("init")["policy"])
        self.assertEqual(path.parent, self.root / "state")
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        cfg = json.loads(path.read_text())
        self.assertEqual(cfg["ssh_host"], "")
        self.assertEqual(cfg["backend"], "demo")
        cfg["max_concurrent_codex_turns"] = 3
        path.write_text(json.dumps(cfg))
        self.invoke("init")
        self.assertEqual(json.loads(path.read_text()), cfg)
        self.assertFalse((self.root / ".gemini").exists())
        self.assertFalse((self.root / ".codex").exists())

    def test_no_unknown_mcp_methods(self):
        self.invoke("init")
        proc = subprocess.Popen(
            [*self.cmd, "serve"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        try:
            for _ in range(80):
                if (self.root / "state" / "control.sock").exists():
                    break
                time.sleep(0.05)
            rpc = [
                ("initialize", {"protocolVersion": "2025-11-25"}),
                ("tools/list", {}),
                ("tools/call", {"name": "status"}),
                ("tools/call", {"name": "_stop"}),
                ("tools/call", {"name": "gpu_probe"}),
            ]
            data = "".join(
                json.dumps(dict(jsonrpc="2.0", method=m, id=i, params=p)) + "\n"
                for i, (m, p) in enumerate(rpc)
            )
            output = subprocess.run(
                [*self.cmd, "mcp"],
                env=self.env,
                text=True,
                input=data,
                capture_output=True,
                timeout=5,
                check=True,
            )
            result = [json.loads(line)["result"] for line in output.stdout.splitlines()]
            self.assertEqual(result[0]["serverInfo"]["name"], "labbaton")
            self.assertEqual(len(result[1]["tools"]), 14)
            self.assertEqual(json.loads(result[2]["content"][0]["text"])["backend"], "demo")
            self.assertTrue(result[3]["isError"])
            self.assertTrue(result[4]["isError"])
            self.invoke("stop")
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=5)

    def test_detached_hook_cannot_create_or_redirect_state(self):
        state = self.root / "state"
        payload = {
            "hookEventName": "PostToolUse",
            "rootConversationId": "example",
            "toolCall": {"name": "mcp_labbaton_submit_task", "args": {"request_id": "example"}},
        }

        def invoke_hook():
            result = subprocess.run(
                [sys.executable, "-m", "labbaton.notify", "hook"],
                env=self.env,
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            self.assertEqual(json.loads(result.stdout), {})

        invoke_hook()
        self.assertFalse(state.exists())
        self.invoke("init")
        external = self.root / "external"
        external.mkdir()
        (state / "notify").symlink_to(external, target_is_directory=True)
        invoke_hook()
        self.assertFalse(list(external.iterdir()))

    def test_bad_ssh_policy(self):
        base = self.root / "policy.json"
        with patch.object(config, "HOME", self.root):
            for bad in ["-V", "bad host", "user@host", "host/dir"]:
                base.write_text(
                    json.dumps(
                        dict(ssh_host=bad, remote_base="/scratch", remote_python="/bin/python3")
                    )
                )
                with self.assertRaises(ValueError):
                    config.policy()

    def test_config_cannot_be_a_repo(self):
        (self.root / "state").mkdir(mode=0o700)
        (self.root / "state" / "README.md").touch()
        self.assertIn("not empty", self.invoke("init", ok=False))


if __name__ == "__main__":
    unittest.main()

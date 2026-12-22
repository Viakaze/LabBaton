"""Linux-only, offline test of the detached supervisor and evidence transport."""

import hashlib
import json
import os
import shlex
import sys
import tempfile
import time
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

FAKE_SMI = """#!/bin/sh
case "$*" in
  *--query-gpu=index,name,memory.total,memory.free,utilization.gpu*)
    printf '%s\\n' '0, Simulation, 8192, 8192, 0' ;;
  *--query-gpu=memory.free*) printf '%s\\n' '8192' ;;
  *--query-gpu=name,driver_version,memory.free,utilization.gpu*)
    printf '%s\\n' 'Simulation, offline, 8192 MiB, 0 %' ;;
  *) exit 2 ;;
esac
"""

# The short-lived process simply writes a result. The release marker allows
# the test to inspect the live supervisor after the transport has closed.
EXPERIMENT = """import json, os, sys, time
from pathlib import Path
deadline = time.monotonic() + 15
while not Path("release").exists():
    if time.monotonic() > deadline:
        sys.exit(2)
    time.sleep(0.05)
with Path("result.json").open("x") as f:
    json.dump({"args": sys.argv[1:], "index": os.environ["CUDA_VISIBLE_DEVICES"]}, f)
print("loopback complete")
"""


@unittest.skipUnless(sys.platform == "linux", "The remote supervisor requires Linux /proc")
class LinuxLoopback(unittest.TestCase):
    def test_detached_experiment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            tools = root / "tools"
            tools.mkdir()
            smi = tools / "nvidia-smi"
            smi.write_text(FAKE_SMI)
            smi.chmod(0o700)
            # No real SSH client, GPU tool, user profile or model credentials
            # are visible to anything started inside this fixture.
            env = {
                "HOME": str(root),
                "TMPDIR": str(root),
                "LABBATON_HOME": str(root / "state"),
                "PYTHONNOUSERSITE": "1",
                "PATH": str(tools),
            }
            with patch.dict(os.environ, env, clear=True):
                venv.EnvBuilder(with_pip=False, symlinks=True).create(root / "runtime")
                self.run_experiment(root)

    def run_experiment(self, root):
        from labbaton import gpu_worker as gpu

        python = str(root / "runtime" / "bin" / "python")
        job = "loopback-test"
        cfg = {
            "ssh_host": "offline-fixture",
            "remote_base": str(root / "jobs"),
            "remote_python": python,
        }
        remote = root / "jobs" / job
        inputs = root / "inputs"
        outputs = root / "outputs"
        inputs.mkdir()
        runner = Path(gpu.__file__).with_name("remote_run.py").read_bytes()
        manifest = {
            "remote_dir": str(remote),
            "wrapper": hashlib.sha256(runner).hexdigest(),
            "inputs": {"experiment.py": hashlib.sha256(EXPERIMENT.encode()).hexdigest()},
            "gpu_index": 0,
            "min_free_mib": 1000,
            "entry": "experiment.py",
            "args": ["two words", "a; b", "$HOME"],
            "outputs": ["result.json"],
        }
        (inputs / "experiment.py").write_text(EXPERIMENT)
        (inputs / "lb-run.py").write_bytes(runner)
        (inputs / "lb-manifest.json").write_text(json.dumps(manifest))
        spec = {"remote_dir": str(remote), "argv": [python, "-I", "-u", "lb-run.py"]}
        transport = gpu._call

        def loopback(argv, payload, timeout):
            self.assertEqual(argv[0], "ssh")
            self.assertEqual(argv[-2], cfg["ssh_host"])
            helper = shlex.split(argv[-1])
            self.assertEqual(helper[:4], ["python3", "-I", "-B", "-c"])
            return transport([python, *helper[1:]], payload, timeout)

        with (
            patch.object(gpu, "policy", return_value=cfg),
            patch.object(gpu, "_call", side_effect=loopback),
            gpu.target(cfg["ssh_host"]),
        ):
            self.assertEqual(gpu.probe()["gpus"][0]["name"], "Simulation")
            self.assertEqual(gpu.status(job)["state"], "missing")
            files = ["experiment.py", "lb-run.py", "lb-manifest.json"]
            staged = gpu.stage(inputs, files, str(remote))
            self.assertCountEqual(staged["uploaded"], files)
            first = gpu.start(job, spec)
            try:
                self.assertIn(first["state"], ("starting", "running"))
                live = self.wait_for_state(gpu, job, {"starting"})
                self.assertEqual(live["state"], "running", live)
                self.assertGreater(live["pid"], 0)
                self.assertEqual(gpu.start(job, spec)["pid"], live["pid"])
            finally:
                (remote / "release").touch()

            done = self.wait_for_state(gpu, job, {"starting", "running"})
            self.assertEqual(done["state"], "succeeded", done)
            self.assertEqual(done["exit_code"], 0)
            self.assertEqual(done["pid"], live["pid"])
            self.assertEqual(gpu.start(job, spec), done)
            self.assertEqual(gpu.logs(job), "loopback complete")
            self.assertTrue(Path(done["log"]).is_relative_to(root))

            for name in ("lb-env.json", "lb-exit.json", "result.json"):
                saved = gpu.fetch(job, str(remote), name, outputs)
                original = (remote / name).read_bytes()
                self.assertEqual(Path(saved["path"]).read_bytes(), original)
                self.assertEqual(saved["sha256"], hashlib.sha256(original).hexdigest())

            env = json.loads((outputs / "lb-env.json").read_bytes())
            self.assertEqual(env["manifest"], manifest)
            self.assertIn("Simulation", env["gpu"])
            exit_info = json.loads((outputs / "lb-exit.json").read_bytes())
            self.assertEqual(exit_info["returncode"], 0)
            self.assertFalse(exit_info["missing"])
            self.assertFalse(exit_info["cancelled"])
            result = json.loads((outputs / "result.json").read_bytes())
            self.assertEqual(result, {"args": manifest["args"], "index": "0"})

    def wait_for_state(self, gpu, job, pending):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            receipt = gpu.status(job)
            if receipt["state"] not in pending:
                return receipt
            time.sleep(0.1)
        self.fail("Supervisor did not leave its pending state")


if __name__ == "__main__":
    unittest.main()

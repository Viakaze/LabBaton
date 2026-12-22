"""Offline-only checks. No network access, model calls or training."""

import hashlib
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from labbaton import gpu_worker as g
from labbaton import remote_job, remote_run


class Transfers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.src, self.remote, self.dest = [base / item for item in ("src", "batch-A", "evidence")]
        setting = patch.object(
            g,
            "policy",
            return_value={
                "ssh_host": "test-host",
                "remote_base": str(base),
                "remote_python": "/opt/example/bin/python",
            },
        )
        setting.start()
        self.addCleanup(setting.stop)
        self.src.mkdir()
        self.dst = str(self.remote)
        self.name = "sample/a 'file.py"
        self.data = b"print('offline')\n"
        (self.src / self.name).parent.mkdir()
        (self.src / self.name).write_bytes(self.data)
        reqs = patch.object(g, "_remote", side_effect=g._host_op)
        self.rpc = reqs.start()
        self.addCleanup(reqs.stop)

    def upload(self):
        return g.stage(self.src, [self.name], self.dst)

    def test_roundtrip(self):
        first = self.upload()
        self.assertEqual(first["uploaded"], [self.name])
        self.assertEqual(first["bytes"], len(self.data))
        self.assertEqual((self.remote / self.name).read_bytes(), self.data)
        self.rpc.reset_mock()
        self.assertEqual(self.upload()["unchanged"], [self.name])
        self.assertEqual(self.rpc.call_count, 1)
        self.assertNotIn("content", self.rpc.call_args.args[0]["files"][self.name])
        for i in range(2):
            receipt = g.fetch("batch-A", self.dst, self.name, self.dest)
            self.assertEqual(receipt["sha256"], first["sha256"][self.name])
            self.assertEqual(Path(receipt["path"]).read_bytes(), self.data)
        (self.dest / self.name).write_bytes(b"edited")
        with self.assertRaises((ValueError, FileExistsError)):
            g.fetch("batch-A", self.dst, self.name, self.dest)
        self.assertEqual((self.dest / self.name).read_bytes(), b"edited")

    def test_conflict_detected_before_upload(self):
        self.upload()
        (self.src / "new.py").write_text("addition")
        (self.src / self.name).write_bytes(b"different")
        with self.assertRaises((FileExistsError, ValueError)):
            g.stage(self.src, ["new.py", self.name], self.dst)
        self.assertFalse((self.remote / "new.py").exists())
        self.assertEqual((self.remote / self.name).read_bytes(), self.data)

    def test_bounds_and_symlinks(self):
        for name in (
            "",
            ".",
            "../escape",
            "/absolute",
            "a//b",
            ".labbaton-stop",
            ".ssh/key",
            ".env",
            "x/../a",
            "access.pem",
            "nested\npath",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                g.stage(self.src, [name], self.dst)
        (self.src / "unsafe").symlink_to(self.src / self.name)
        with self.assertRaises(OSError):
            g.stage(self.src, ["unsafe"], self.dst)
        self.remote.symlink_to(self.src)
        with self.assertRaises(OSError):
            self.upload()
        with self.assertRaises(OSError):
            g.cooperative_stop(self.dst)
        self.assertFalse((self.src / ".labbaton-stop").exists())

    def test_size_limits(self):
        with patch.object(g, "MAX_STAGE", 4), self.assertRaises(ValueError):
            self.upload()
        self.assertFalse(self.remote.exists())
        self.upload()
        with patch.object(g, "MAX_FETCH", 4), self.assertRaises(ValueError):
            g.fetch("batch-A", self.dst, self.name, self.dest)
        self.assertFalse(self.dest.exists())

    def test_cooperative_cancel_requires_existing_directory(self):
        with self.assertRaises(FileNotFoundError):
            g.cooperative_stop(self.dst)
        self.assertFalse(self.remote.exists())
        self.remote.mkdir()
        first = g.cooperative_stop(self.dst)
        self.assertTrue(first["requested"])
        self.assertTrue(first["created"])
        self.assertFalse(g.cooperative_stop(self.dst)["created"])
        self.assertEqual((self.remote / ".labbaton-stop").read_bytes(), b"")


class RemoteContract(unittest.TestCase):
    def setUp(self):
        cfg = {
            "remote_base": "/jobs",
            "remote_python": "/opt/example/bin/python",
            "ssh_host": "example-target",
        }
        settings = patch.object(g, "policy", return_value=cfg)
        settings.start()
        self.addCleanup(settings.stop)
        self.cfg = cfg
        self.spec = {
            "remote_dir": "/jobs/demo/batch-A",
            "argv": [cfg["remote_python"], "-I", "-u", "lb-run.py"],
        }

    def test_alias_pin_and_no_ssh_when_disabled(self):
        with patch.object(g, "_call") as call:
            for alias in ("", "user@host", "-V", "a b", "a;b", "host/dir", None):
                self.cfg["ssh_host"] = alias
                for action in (
                    g.probe,
                    lambda: g.status("batch-A"),
                    lambda: g.start("batch-A", self.spec),
                ):
                    with self.assertRaises(ValueError):
                        action()
            self.cfg["ssh_host"] = "example-target"
            with self.assertRaises(ValueError), g.target("wrong-host"):
                g.status("batch-A")
            with g.target("example-target"):
                self.cfg["ssh_host"] = "changed"
                self.assertEqual(g._settings()["host"], "example-target")
            self.assertEqual(g._settings()["host"], "changed")
            call.assert_not_called()

    def test_argv_and_receipt(self):
        result = {"state": "failed", "exit_code": 66, "pid": 71, "job_id": "batch-A"}
        with patch.object(g, "_call", return_value=result) as invoke:
            self.assertEqual(g.start("batch-A", self.spec), result)
            command, data = invoke.call_args.args
            self.assertEqual(command[-2], self.cfg["ssh_host"])
            self.assertNotIn(self.spec["remote_dir"], command[-1])
            self.assertIn("StrictHostKeyChecking=yes", command)
            self.assertIn("BatchMode=yes", command)
            self.assertEqual(
                json.loads(data),
                {
                    "op": "start",
                    "job_id": "batch-A",
                    "cwd": self.spec["remote_dir"],
                    "argv": self.spec["argv"],
                },
            )
            self.assertEqual(g.status("batch-A"), result)
        for state in ("unknown", "conflict", "missing", "launch_error", "starting"):
            with patch.object(g, "_call", return_value={"job_id": "batch-A", "state": state}):
                self.assertEqual(g.status("batch-A")["state"], state)

    def test_corrupt_response_no_retry(self):
        for item in (
            {"state": "running"},
            {"state": "succeeded", "pid": 7, "exit_code": 1},
            {"state": "failed", "pid": 8, "exit_code": 0},
        ):
            with patch.object(g, "_call", return_value=dict(job_id="batch-A", **item)) as mock:
                with self.assertRaises(g.GPUError):
                    g.start("batch-A", self.spec)
                self.assertEqual(mock.call_count, 1)

    def test_unconfirmed_receipt_is_not_resubmitted(self):
        with patch.object(g, "_call", side_effect=g.GPUError("timeout")) as invoke:
            with self.assertRaises(g.GPUError):
                g.start("batch-A", self.spec)
            self.assertEqual(invoke.call_count, 1)

    def test_forbidden_jobs(self):
        with patch.object(g, "_call") as call:
            for job_id in ("../job", "", "a" * 97):
                with self.assertRaises(ValueError):
                    g.status(job_id)
            for cmd in ([], "ls", ["screen"], ["x\x00"]):
                with self.assertRaises(ValueError):
                    g.start("batch-A", dict(self.spec, argv=cmd))
            for remote in ("/jobs", "/jobs-other/demo/batch-A", "/jobs/demo/other-job"):
                with self.assertRaises(ValueError):
                    g.start("batch-A", dict(self.spec, remote_dir=remote))
            call.assert_not_called()

    def test_fake_ssh_protocol_is_data_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = str(Path(tmp).resolve())
            name = "a; echo broken 'quoted' $HOME"
            (Path(directory) / name).write_bytes(b"ok")
            req = {"op": "read", "root": directory, "name": name, "limit": 2}
            execute = g._call

            def stub(argv, payload, timeout):
                self.assertEqual(argv[0], "ssh")
                self.assertEqual(argv[-2], self.cfg["ssh_host"])
                self.assertNotIn(name, argv[-1])
                self.assertEqual(json.loads(payload), req)
                return execute([sys.executable, *shlex.split(argv[-1])[1:]], payload, timeout)

            with patch.object(g, "_call", side_effect=stub):
                self.assertEqual(g._remote(req), g._host_op(req))

    def test_supervisor_state_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve() / "batch-A"
            directory.mkdir()
            self.assertEqual(remote_job.receipt(directory)["state"], "missing")
            state = {"fingerprint": "one", "created": 0, "state": "starting"}
            remote_job.write_state(directory, state)
            self.assertEqual(remote_job.receipt(directory, "two")["state"], "conflict")
            self.assertEqual(remote_job.receipt(directory, "one")["state"], "unknown")
            state.update(pid=1234, identity={"start": 111}, state="running")
            remote_job.write_state(directory, state)
            with patch.object(remote_job, "identity", return_value=state["identity"]):
                self.assertEqual(remote_job.receipt(directory)["pid"], 1234)
            with patch.object(remote_job, "identity", return_value={"start": 112}):
                self.assertEqual(remote_job.receipt(directory)["state"], "unknown")
            state.update(state="succeeded", exit_code=0)
            remote_job.write_state(directory, state)
            result = remote_job.receipt(directory)
            self.assertEqual(result["state"], "succeeded")
            self.assertNotIn("fingerprint", result)
            self.assertNotIn("identity", result)

    def test_duplicate_start_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            req = {
                "op": "start",
                "job_id": "batch-A",
                "cwd": str(base / "batch-A"),
                "argv": self.spec["argv"],
            }
            (base / "batch-A").mkdir()
            directory = base / ".local/state/labbaton/jobs/batch-A"
            directory.mkdir(parents=True)
            fingerprint = hashlib.sha256(json.dumps([req["cwd"], req["argv"]]).encode()).hexdigest()
            remote_job.write_state(
                directory,
                {"state": "succeeded", "exit_code": 0, "pid": 5432, "fingerprint": fingerprint},
            )
            with (
                patch.dict(os.environ, HOME=str(base)),
                patch.object(sys, "platform", "linux"),
                patch.object(Path, "is_file", return_value=True),
                patch.object(os, "fork") as fork,
            ):
                self.assertEqual(remote_job.handle(req)["pid"], 5432)
                req["argv"][0] = "/different/python"
                self.assertEqual(remote_job.handle(req)["state"], "conflict")
                fork.assert_not_called()

    def test_simulated_experiment_evidence(self):
        for present in (True, False):
            with self.subTest(present=present), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                runner = Path(remote_run.__file__).resolve()
                contents = b"# never executed"
                (root / "entry.py").write_bytes(contents)
                if present:
                    (root / "result.txt").write_text("offline")
                manifest = {
                    "remote_dir": str(root),
                    "wrapper": hashlib.sha256(runner.read_bytes()).hexdigest(),
                    "entry": "entry.py",
                    "inputs": {"entry.py": hashlib.sha256(contents).hexdigest()},
                    "args": ["--input", "two words"],
                    "outputs": ["result.txt"],
                    "gpu_index": 1,
                    "min_free_mib": 1000,
                }
                (root / "lb-manifest.json").write_text(json.dumps(manifest))
                cwd = os.getcwd()
                try:
                    os.chdir(root)
                    with (
                        patch.dict(os.environ, HOME=str(root)),
                        patch.object(remote_run.subprocess, "Popen") as run,
                        patch.object(
                            remote_run.subprocess, "check_output", side_effect=["2000", "simulated"]
                        ),
                        patch.object(remote_run.platform, "platform", return_value="offline"),
                        patch.object(
                            remote_run.importlib.metadata, "distributions", return_value=[]
                        ),
                        patch.object(remote_run, "live_group", return_value=False),
                    ):
                        run.return_value.poll.return_value = 0
                        run.return_value.wait.return_value = 0
                        self.assertEqual(remote_run.main(), 0 if present else 66)
                        self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], "1")
                        run.assert_called_once_with(
                            [sys.executable, "-u", "--", "entry.py", "--input", "two words"],
                            start_new_session=True,
                        )
                finally:
                    os.chdir(cwd)
                env = json.loads((root / "lb-env.json").read_text())
                self.assertEqual(env["manifest"], manifest)
                outcome = json.loads((root / "lb-exit.json").read_text())
                self.assertEqual(outcome["missing"], [] if present else ["result.txt"])
                self.assertEqual(outcome["returncode"], 0 if present else 66)

    def test_wrapper_refuses_modified_input_and_pending_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = Path(remote_run.__file__).resolve()
            manifest = {
                "remote_dir": str(root),
                "wrapper": hashlib.sha256(runner.read_bytes()).hexdigest(),
                "entry": "entry.py",
                "inputs": {"entry.py": hashlib.sha256(b"").hexdigest()},
            }
            (root / "lb-manifest.json").write_text(json.dumps(manifest))
            (root / "entry.py").write_text("different")
            cwd = os.getcwd()
            try:
                os.chdir(root)
                with patch.object(remote_run.subprocess, "Popen") as run:
                    with self.assertRaises(ValueError):
                        remote_run.main()
                    (root / "entry.py").write_bytes(b"")
                    (root / ".labbaton-stop").touch()
                    self.assertEqual(remote_run.main(), 130)
                    run.assert_not_called()
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()

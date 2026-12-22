"""Use a private fake home and simulated launchd, even on macOS."""

import fcntl
import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from labbaton import autostart as agent
from labbaton import config


class AutostartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / "state with space"
        self.plist = self.home / "Library" / "LaunchAgents" / f"{agent.LABEL}.plist"
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{agent.LABEL}"
        self.job = None
        self.changes = []
        self.bootstrap_error = False
        settings = (
            patch.dict(os.environ, HOME=str(self.home), LABBATON_HOME=str(self.state)),
            patch.multiple(config, HOME=self.state, SOCKET=str(self.state / "control.sock")),
            patch("sys.platform", "darwin"),
            patch("subprocess.run", side_effect=self.launchctl),
        )
        for setting in settings:
            setting.start()
            self.addCleanup(setting.stop)
        config.initialize()

    def launchctl(self, argv, **kwargs):
        program, action, *args = argv
        self.assertEqual(program, "/bin/launchctl")
        self.assertIn("timeout", kwargs)
        if action == "print":
            self.assertEqual(args, [self.target])
            if self.job is None:
                return subprocess.CompletedProcess(argv, 113, "", "Could not find service")
            return subprocess.CompletedProcess(argv, 0, self.job, "")
        self.changes.append(action)
        if action == "bootstrap":
            self.assertEqual(args, [self.domain, str(self.plist)])
            self.assertTrue(self.plist.exists())
            if self.bootstrap_error:
                return subprocess.CompletedProcess(argv, 5, "", "failure")
        else:
            self.assertIn(action, ("kickstart", "bootout"))
            self.assertEqual(args, [self.target])
        self.job = f"path = {self.plist}\nstate = running\npid = 123\n"
        if action == "bootout":
            self.job = None
        return subprocess.CompletedProcess(argv, 0, "", "")

    def test_registration_lifecycle(self):
        self.assertFalse(agent.configure("status")["installed"])
        self.assertFalse(self.plist.parent.exists())
        with patch.dict(os.environ, EXAMPLE_SECRET="never-store-this"):
            result = agent.configure("install")
        self.assertTrue(result["installed"] and result["loaded"])
        self.assertNotIn(b"never-store-this", self.plist.read_bytes())
        job = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(
            job["ProgramArguments"], [agent.sys.executable, "-I", "-m", "labbaton", "serve"]
        )
        self.assertEqual(job["EnvironmentVariables"]["LABBATON_HOME"], str(self.state))
        self.assertTrue(job["RunAtLoad"])
        self.assertEqual(job["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(job["Umask"], 0o077)
        self.assertEqual(self.plist.stat().st_mode & 0o777, 0o600)
        for key in ("StandardOutPath", "StandardErrorPath"):
            log = Path(job[key])
            self.assertEqual(log.parent, self.state / "logs")
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            self.assertEqual(log.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(agent.configure("install")["changed"])
        self.assertTrue(agent.configure("status")["loaded"])
        with self.assertRaisesRegex(RuntimeError, "stop"):
            agent.configure("remove")
        self.assertEqual(self.changes, ["bootstrap"])
        self.job = f"path = {self.plist}\nstate = not running\n"
        self.assertTrue(agent.configure("install")["changed"])
        self.job = f"path = {self.plist}\nstate = not running\n"
        self.assertFalse(agent.configure("remove")["installed"])
        self.assertFalse(agent.configure("remove")["changed"])
        self.assertFalse(self.plist.exists())
        self.assertTrue(log.exists())
        self.assertEqual(self.changes, ["bootstrap", "kickstart", "bootout"])

    def test_running_daemon_blocks_new_registration_and_removal(self):
        lock = self.state / "daemon.lock"
        lock.touch(mode=0o600)
        with lock.open() as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "active"):
                agent.configure("install")
            self.assertFalse(self.plist.exists())
        agent.configure("install")
        self.job = f"path = {self.plist}\nstate = waiting\n"
        with lock.open() as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "active"):
                agent.configure("remove")
        self.assertEqual(self.changes, ["bootstrap"])
        self.assertTrue(self.plist.exists())

    def test_changed_or_foreign_registration(self):
        agent.configure("install")
        original = self.plist.read_bytes()
        other = self.home / "another"
        other.mkdir(mode=0o700)
        (other / "policy.json").write_text("{}")
        with patch.object(config, "HOME", other):
            for action in ("install", "remove"):
                with self.assertRaises(RuntimeError):
                    agent.configure(action)
        self.assertEqual(self.plist.read_bytes(), original)
        self.job = f"path = {other}\nstate = not running\n"
        for action in ("install", "remove"):
            with self.assertRaises(RuntimeError):
                agent.configure(action)
        self.job = None
        self.plist.write_bytes(b"edited")
        for action in ("install", "remove"):
            with self.assertRaises(RuntimeError):
                agent.configure(action)
        self.assertEqual(self.plist.read_bytes(), b"edited")
        self.assertEqual(self.changes, ["bootstrap"])

    def test_links_rejected(self):
        logs = self.state / "logs"
        logs.mkdir(mode=0o700)
        target = self.home / "untouched"
        for link in (logs / "service.out.log", self.plist, self.plist.parent):
            link.parent.mkdir(parents=True, exist_ok=True)
            if link == self.plist.parent:
                link.rmdir()
            link.symlink_to(target)
            with self.assertRaises(RuntimeError):
                agent.configure("install")
            link.unlink()
        self.assertFalse(target.exists())
        self.assertFalse(self.changes)

    def test_failed_registration_preserves_existing_file(self):
        self.bootstrap_error = True
        with self.assertRaises(RuntimeError):
            agent.configure("install")
        self.assertFalse(self.plist.exists())
        self.bootstrap_error = False
        agent.configure("install")
        original = self.plist.read_bytes()
        self.job = None
        self.bootstrap_error = True
        with self.assertRaises(RuntimeError):
            agent.configure("install")
        self.assertEqual(self.plist.read_bytes(), original)
        self.assertFalse(agent.configure("remove")["installed"])
        self.assertNotIn("bootout", self.changes)

    def test_registration_timeout_after_launch(self):
        def delayed(argv, **kwargs):
            result = self.launchctl(argv, **kwargs)
            if argv[1] == "bootstrap":
                raise subprocess.TimeoutExpired(argv, 15)
            return result

        with patch("subprocess.run", side_effect=delayed):
            with self.assertRaises(subprocess.TimeoutExpired):
                agent.configure("install")
        self.assertTrue(self.plist.exists())
        self.assertFalse(agent.configure("install")["changed"])
        self.assertEqual(self.changes, ["bootstrap"])

    def test_service_restarts_during_removal(self):
        agent.configure("install")
        running = self.job
        self.job = f"path = {self.plist}\nstate = not running\n"

        def restarted(argv, **kwargs):
            result = self.launchctl(argv, **kwargs)
            self.job = running
            return result

        with patch("subprocess.run", side_effect=restarted):
            with self.assertRaisesRegex(RuntimeError, "changed"):
                agent.configure("remove")
        self.assertTrue(self.plist.exists())
        self.assertEqual(self.changes, ["bootstrap"])

    def test_errors_are_not_absence(self):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "error")):
            with self.assertRaisesRegex(RuntimeError, "GUI login"):
                agent.configure("install")
        self.assertFalse(self.plist.exists())

    def test_unsupported_and_uninitialized(self):
        with patch("sys.platform", "linux"), patch("subprocess.run") as run:
            for action in ("install", "status", "remove"):
                with self.assertRaisesRegex(RuntimeError, "macOS"):
                    agent.configure(action)
            run.assert_not_called()
        (self.state / "policy.json").unlink()
        with self.assertRaisesRegex(ValueError, "init"):
            agent.configure("install")
        self.assertFalse(self.plist.exists())


if __name__ == "__main__":
    unittest.main()

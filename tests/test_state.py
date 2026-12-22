"""Private state, dashboard language and historical receipts."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from labbaton import config, director


class PrivateStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lb-", dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        home = self.home = self.root / "state"
        for p in (
            patch.dict(os.environ, HOME=str(self.root)),
            patch.multiple(config, HOME=home, SOCKET=str(home / "control.sock")),
            patch.multiple(
                director,
                HOME=home,
                SOCKET=str(home / "control.sock"),
                db=None,
                dashboard_language="en",
                create=True,
            ),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_refuse_repo_or_worktree(self):
        marker = self.root / ".git"
        for kind in ("file", "dir"):
            marker.touch() if kind == "file" else marker.mkdir()
            with self.assertRaisesRegex(ValueError, "outside Git"):
                config.initialize()
            self.assertFalse(self.home.exists())
            marker.unlink() if kind == "file" else marker.rmdir()

    def test_rehearsal_never_runs(self):
        config.initialize()
        (self.home / "REHEARSAL_ONLY").touch()
        with (
            patch.object(
                director.socketserver, "ThreadingUnixStreamServer", side_effect=AssertionError
            ),
            self.assertRaisesRegex(ValueError, "rehearsal"),
        ):
            director.serve()
        self.assertFalse((self.home / "ledger.db").exists())

    def test_private_subdirectories_cannot_redirect(self):
        config.initialize()
        for name in ("personal", "runs", "notify", "ledger.db", "daemon.lock", "service.log"):
            child = self.home / name
            child.symlink_to(self.root / "other")
            with self.assertRaisesRegex(ValueError, "link"):
                config.validate_location()
            child.unlink()

    def test_private_policy_link(self):
        cfg = config.initialize()
        os.link(cfg, self.root / "copy")
        with self.assertRaisesRegex(ValueError, "hard links"):
            config.policy()

    def test_localized_history_and_no_remote_replay(self):
        config.initialize()
        (self.home / "personal").mkdir()
        (self.home / "personal/desktop.json").write_text(json.dumps({"language": "zh-CN"}))
        director.init()
        self.addCleanup(director.db.close)
        job = dict(
            id="sample-archive",
            project="example",
            kind="gpu",
            legacy_remote=True,
            goal="<Project>",
            sent_at=123,
            receipt={"state": "succeeded", "pid": 123},
        )
        root = director.folder(job)
        root.mkdir(parents=True)
        with director.tx():
            director.save(job, "accepted")
        page = (self.home / "index.html").read_text()
        self.assertIn("已验收", page)
        self.assertIn("工作记录", page)
        self.assertIn("&lt;Project&gt;", page)
        with patch.object(director, "gpu") as worker:
            params = dict(work_id=job["id"], tail=1)
            w = director.dispatch("inspect_work", params)
            self.assertEqual(w["log_source"], "unavailable")
            (root / "output.log").write_text("one\ntwo\n")
            self.assertEqual(director.dispatch("inspect_work", params)["log_tail"], "two")
            for action in ("cancel", "reconcile"):
                with self.assertRaisesRegex(ValueError, "archived job"):
                    director.dispatch(
                        "control", dict(work_id=job["id"], project="example", action=action)
                    )
            with self.assertRaisesRegex(ValueError, "archived job"):
                director.dispatch(
                    "run_experiment",
                    dict(work_id=job["id"], request_id="retry", digest="fake", review="test"),
                )
            director.schedule()
            self.assertFalse(worker.mock_calls)

"""Offline director state tests. Everything runs in a private temporary HOME.

Workers execute deterministically under mocks. No sockets, SSH, Codex or training.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from labbaton import config
from labbaton import director as d


class DirectorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        state = home / ".test-state"
        self.root = home / "project"
        self.root.mkdir()
        (self.root / "entry.py").write_text("# test fixture only")
        self.base = home / "fake-runtime"
        self.base.mkdir()
        (self.base / "remote_run.py").write_text("# test runner fixture")
        self.config = dict(config.DEFAULTS, backend="codex", ssh_host="mock-node")
        self.config.update(
            model="fake-model",
            min_free_mib=1024,
            gpu_index=0,
            remote_base="/mock/projects",
            remote_python="/mock/python",
            max_concurrent_codex_turns=2,
            allow_model_fallback=False,
            allow_effort_fallback=False,
        )
        self.write_policy()
        for p in (
            patch.dict(os.environ, HOME=str(home), LABBATON_HOME=str(state)),
            patch.object(config, "HOME", self.base),
            patch.multiple(
                d,
                HOME=state,
                BASE=self.base,
                db=None,
                SOCKET=str(state / "socket"),
                active=set(),
                stops={},
                create=True,
            ),
            patch.object(d, "stamp", return_value=2000000),
            patch.object(d, "gpu", autospec=True),
            patch.object(d, "cx", autospec=True),
        ):
            p.start()
            self.addCleanup(p.stop)
        d.init()
        self.addCleanup(lambda: d.db.close())
        self.assertEqual(Path(d.db.execute("pragma database_list").fetchone()[2]).parent, state)
        d.gpu.probe.return_value = dict(
            gpus=[dict(index=0, total_mib=22000, free_mib=21000, utilization_pct=0)],
            free_disk_bytes=2**34,
        )
        d.gpu.stage.return_value = {"sent": 2}
        d.gpu.start.return_value = {"state": "running", "pid": 321}
        d.gpu.status.return_value = {"state": "running", "pid": 321}
        d.gpu.logs.return_value = "mock SSH log"
        d.gpu.cooperative_stop.return_value = {}
        d.cx.run.side_effect = self.fake_codex
        self.call(
            "project_register", project="P1", root=str(self.root), goal="test", request_id="P"
        )

    def write_policy(self):
        (self.base / "policy.json").write_text(json.dumps(self.config))

    @staticmethod
    def call(method, **params):
        return d.dispatch(method, params)

    @staticmethod
    def fake_codex(policy, task, emit, cancel):
        emit(
            "thread",
            {"thread_id": "mock_thread", "model": policy["model"], "effort": task["effort"]},
        )
        emit("turn", {"thread_id": "mock_thread", "turn_id": "mock_turn"})
        return dict(
            text="answer",
            thread_id="mock_thread",
            turn_id="mock_turn",
            model=policy["model"],
            effort=task["effort"],
        )

    def submit(self, uid="C", **fields):
        args = dict(
            project="P1",
            prompt="test",
            effort="xhigh",
            effort_reason="test",
            acceptance=["must reproduce"],
            request_id=uid,
        )
        args.update(fields)
        return self.call("submit_task", **args)["work_id"]

    def prepare(self, **fields):
        args = dict(
            project="P1",
            request_id="prep",
            goal="test",
            entry="entry.py",
            outputs=["metric.json"],
            files=["entry.py"],
        )
        args.update(fields)
        return self.call("prepare_experiment", **args)

    def launch(self, job=None, **fields):
        job = job or self.prepare()
        args = dict(request_id="run", work_id=job["work_id"], digest=job["digest"], review="ok")
        args.update(fields)
        return self.call("run_experiment", **args)["work_id"]

    def inspect(self, wid):
        return self.call("inspect_work", work_id=wid)

    def decide(self, wid, verdict="accept", **params):
        return self.call("decide", work_id=wid, verdict=verdict, reason="test", **params)

    def tick(self):
        # Drain jobs after schedule() releases its transaction, matching the real daemon.
        threads = []

        def capture(target, args, daemon):
            return Mock(start=lambda: threads.append((target, args)))

        with patch.object(d.threading, "Thread", side_effect=capture):
            d.schedule()
        for target, args in threads:
            target(*args)
        d.stamp.return_value += 600

    def reboot(self):
        self.assertFalse(d.active)
        d.db.close()
        d.init()

    def test_project_under_home_with_alias_and_private_state_boundary(self):
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root.parent, target_is_directory=True)
        with patch.dict(os.environ, HOME=str(alias)):
            proj = self.call(
                "project_register",
                project="alias",
                root=str(alias / "project"),
                goal="alias check",
                request_id="alias",
            )
            self.assertEqual(proj["root"], str(self.root))
            with self.assertRaises(ValueError):
                self.call(
                    "project_register", project="bad", root=str(alias), goal="no", request_id="bad"
                )

    def test_submit_dedup_content_conflict(self):
        wid = self.submit()
        self.assertEqual(self.submit(), wid)
        with self.assertRaises(ValueError):
            self.submit(prompt="different")
        self.tick()
        self.assertEqual(self.submit(), wid)
        self.assertEqual(self.inspect(wid)["state"], "review")
        self.assertEqual(d.cx.run.call_count, 1)
        self.assertEqual(self.call("list_work", project="P1")["count"], 1)

    def test_missing_effort_unauthorized_policy_or_override_fails_closed(self):
        for fields in [
            dict(effort=""),
            dict(effort_reason=" "),
            dict(effort="ultra"),
            dict(effort="persistent"),
            dict(model="other"),
            dict(acceptance=[]),
        ]:
            with self.assertRaises(ValueError):
                self.submit(**fields)
        for setting in ["allow_model_fallback", "allow_effort_fallback"]:
            self.config[setting] = True
            self.write_policy()
            with self.assertRaises(ValueError):
                self.submit()
            self.config[setting] = False
        self.assertEqual(d.works(), [])
        d.cx.run.assert_not_called()

    def test_worker_failure_is_never_accepted_or_retried_as_lower_model(self):
        wid = self.submit(effort="max")
        d.cx.run.side_effect = RuntimeError("requested model not listed")
        self.tick()
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "failed")
        d.cx.run.assert_called_once()
        self.assertEqual(d.cx.run.call_args.args[1]["effort"], "max")
        with self.assertRaises(ValueError):
            self.decide(wid)

    def test_dependencies_wait_for_accepted_successor(self):
        before = self.submit("before")
        after = self.submit("after", depends_on=[before])
        self.tick()
        self.assertEqual(self.inspect(before)["report"], "answer")
        self.assertEqual(self.inspect(after)["state"], "queued")
        child = self.decide(
            before,
            "rework",
            request_id="fix",
            prompt="again",
            effort="max",
            effort_reason="independent check",
        )["work_id"]
        self.tick()
        self.assertEqual(self.inspect(before)["state"], "superseded")
        self.assertEqual(self.inspect(child)["state"], "review")
        self.assertEqual(d.cx.run.call_args.args[1]["thread_id"], "mock_thread")
        self.assertEqual(d.cx.run.call_args.args[1]["effort"], "max")
        self.assertEqual(self.inspect(after)["state"], "queued")
        self.decide(child)
        self.tick()
        self.assertEqual(self.inspect(after)["state"], "review")

    def test_model_changed_while_queued_starts_fresh_thread(self):
        wid = self.submit()
        self.tick()
        child = self.decide(
            wid,
            "rework",
            request_id="redo",
            prompt="again",
            effort="high",
            effort_reason="revision",
        )["work_id"]
        self.config["model"] = "another-model"
        self.write_policy()
        self.tick()
        self.assertEqual(self.inspect(child)["model"], "another-model")
        self.assertNotIn("thread_id", d.cx.run.call_args.args[1])

    def test_pause_resume_cancel_and_rejected_dependency(self):
        first = self.submit("first")
        other = self.submit("other", depends_on=[first])
        self.call("control", project="P1", action="pause")
        self.tick()
        d.cx.run.assert_not_called()
        self.call("control", project="P1", action="cancel", work_id=first)
        self.call("control", project="P1", action="resume")
        self.tick()
        self.assertEqual(self.inspect(first)["state"], "cancelled")
        self.assertEqual(self.inspect(other)["state"], "blocked")
        d.cx.run.assert_not_called()

    def test_workspace_is_an_isolated_snapshot(self):
        wid = self.submit(sandbox="workspace-write", files=["entry.py"])
        dest = Path(self.inspect(wid)["cwd"]) / "entry.py"
        self.assertNotEqual(dest.resolve(), self.root / "entry.py")
        self.assertEqual(dest.read_text(), "# test fixture only")
        dest.write_text("# worker result")
        self.assertEqual((self.root / "entry.py").read_text(), "# test fixture only")
        (self.root / "link.py").symlink_to(self.root / "entry.py")
        for path in ("../entry.py", "link.py", ".ssh/id_rsa", "token.key"):
            with self.assertRaises(ValueError):
                self.submit("unsafe", sandbox="workspace-write", files=[path])

    def test_notifications_and_event_lease(self):
        wid = self.submit()
        self.call("bind", request_id="C", conversation_id="c1")
        self.tick()
        notifications = self.call("notifications")["items"]
        self.assertEqual([x["work_id"] for x in notifications], [wid])
        self.call("sent", event_id=notifications[0]["event_id"])
        self.assertFalse(self.call("notifications")["items"])
        self.assertEqual(len(self.call("claim_events", project="P1")["events"]), 1)
        self.assertEqual(self.call("claim_events", project="P1")["events"], [])
        d.stamp.return_value += 601
        self.assertEqual(len(self.call("claim_events", project="P1")["events"]), 1)
        self.decide(wid)
        d.stamp.return_value += 601
        self.assertEqual(self.call("claim_events", project="P1")["events"], [])

    def test_abandoned_codex_is_uncertain_on_restart(self):
        wid = self.submit()
        with d.tx():
            d.save(d.work(wid), "running")
        self.reboot()
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "uncertain")
        d.cx.run.assert_not_called()

    def test_gpu_manifest_digest_and_input_integrity(self):
        job = self.prepare()
        with self.assertRaises(ValueError):
            self.launch(job, digest="wrong")
        self.assertEqual(self.inspect(job["work_id"])["state"], "prepared")
        wid = self.launch(job)
        (Path(job["artifacts"]) / "inputs" / "entry.py").write_text("tampered")
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "blocked")
        d.gpu.stage.assert_not_called()
        d.gpu.start.assert_not_called()

    def test_unavailable_remote_capacity_keeps_gpu_work_queued(self):
        wid = self.launch()
        d.gpu.probe.return_value["gpus"][0]["free_mib"] = 1
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "queued")
        d.gpu.stage.assert_not_called()
        d.gpu.start.assert_not_called()
        d.cx.run.assert_not_called()

    def test_lost_start_receipt_rechecks_same_remote_job_on_restart(self):
        wid = self.launch()
        d.gpu.start.side_effect = RuntimeError("connection lost")
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "submitted")
        self.reboot()
        self.tick()
        d.gpu.status.assert_called_once_with(wid)
        d.gpu.start.assert_called_once()
        self.assertEqual(self.inspect(wid)["receipt"]["pid"], 321)

    def test_lost_start_retries_only_after_missing_with_identical_spec(self):
        wid = self.launch()
        d.gpu.start.side_effect = [
            RuntimeError("connection lost"),
            {"state": "running", "pid": 321},
        ]
        d.gpu.status.return_value = {"state": "missing"}
        self.tick()
        self.tick()
        self.assertEqual(d.gpu.start.call_count, 2)
        self.assertEqual(d.gpu.start.call_args_list[0], d.gpu.start.call_args_list[1])
        d.gpu.stage.assert_called_once()
        d.gpu.status.assert_called_once_with(wid)

    def test_unknown_receipt_pauses_job_without_new_start(self):
        wid = self.launch()
        self.tick()
        d.gpu.status.return_value = {"state": "unknown"}
        self.tick()
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "uncertain")
        with self.assertRaises(ValueError):
            self.decide(wid)
        d.gpu.start.assert_called_once()

    def test_nonzero_remote_exit_is_not_a_success(self):
        wid = self.launch()
        self.tick()
        d.gpu.status.return_value = {"state": "failed", "exit_code": 66, "pid": 321}
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "failed")
        with self.assertRaises(ValueError):
            self.decide(wid)
        d.gpu.fetch.assert_not_called()

    def test_evidence_retrieval_and_review_gate(self):
        job = self.prepare()
        wid = self.launch(job)
        self.tick()
        d.gpu.status.return_value = {"state": "succeeded", "exit_code": 0, "pid": 321}

        def mock_fetch(job_id, remote, name, dest):
            self.assertEqual(job_id, wid)
            files = {
                "lb-env.json": {"manifest": job["manifest"]},
                "lb-exit.json": {"returncode": 0, "missing": []},
                "metric.json": {"accuracy": 0.5},
            }
            Path(dest).mkdir(exist_ok=True, parents=True)
            out = Path(dest) / name
            out.write_text(json.dumps(files[name]))
            return {"bytes": out.stat().st_size, "name": name}

        d.gpu.fetch.side_effect = mock_fetch
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "review")
        self.assertEqual(d.gpu.fetch.call_count, 3)
        self.assertEqual(self.decide(wid)["state"], "accepted")
        self.assertNotIn(wid, self.call("project_brief", project="P1")["pending"])

    def test_quota_and_remote_single_slot(self):
        for i in range(3):
            self.submit("C" + str(i))
        first = self.launch()
        second = self.launch(self.prepare(request_id="prep2"), request_id="run2")
        self.tick()
        self.assertEqual(d.cx.run.call_count, 2)
        d.gpu.start.assert_called_once()
        self.assertEqual(self.inspect(first)["state"], "running")
        self.assertEqual(self.inspect(second)["state"], "queued")
        self.tick()
        self.assertEqual(d.cx.run.call_count, 3)
        d.gpu.start.assert_called_once()
        self.assertEqual(self.inspect(second)["state"], "queued")

    def test_gpu_cancel_requires_remote_exit_confirmation(self):
        wid = self.launch()
        self.tick()
        self.call("control", project="P1", action="cancel", work_id=wid)
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "cancelling")
        d.gpu.status.return_value = dict(state="failed", exit_code=130, pid=321)
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "cancelled")
        d.gpu.cooperative_stop.assert_called_once()
        d.gpu.start.assert_called_once()

    def test_evidence_mismatch_blocks_approval(self):
        wid = self.launch()
        self.tick()
        d.gpu.status.return_value = dict(state="succeeded", exit_code=0, pid=321)

        def fake_fetch(wid, remote, name, dest):
            Path(dest).mkdir(exist_ok=True, parents=True)
            out = Path(dest) / name
            out.write_text(json.dumps(dict(manifest={"wrong": True}, returncode=0, missing=[])))
            return dict(bytes=out.stat().st_size, name=name)

        d.gpu.fetch.side_effect = fake_fetch
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "blocked")
        with self.assertRaises(ValueError):
            self.decide(wid)

    def test_no_dependency_on_another_project(self):
        other = self.root / "other"
        other.mkdir()
        self.call("project_register", project="P2", root=str(other), goal="test", request_id="P2")
        first = self.submit()
        with self.assertRaises(ValueError):
            self.submit("C2", project="P2", depends_on=[first])

    def test_prepared_manifest_never_dispatches_until_review(self):
        job = self.prepare()
        self.tick()
        self.assertEqual(self.inspect(job["work_id"])["state"], "prepared")
        d.gpu.start.assert_not_called()
        d.gpu.stage.assert_not_called()
        d.gpu.probe.assert_not_called()

    def test_known_pid_cannot_be_resubmitted_after_missing_on_reconcile(self):
        wid = self.launch()
        self.tick()
        d.gpu.status.return_value = dict(state="missing")
        self.tick()
        self.assertEqual(self.inspect(wid)["state"], "uncertain")
        self.reboot()
        self.call("control", project="P1", action="reconcile", work_id=wid)
        self.tick()
        d.gpu.start.assert_called_once()
        self.assertEqual(self.inspect(wid)["state"], "uncertain")

    def test_repeated_fetch_failure_reaches_blocked(self):
        wid = self.launch()
        self.tick()
        d.gpu.status.return_value = dict(state="succeeded", exit_code=0, pid=321)
        d.gpu.fetch.side_effect = RuntimeError("mock SSH disconnected during fetch")
        for _ in range(5):
            self.tick()
        self.assertEqual(self.inspect(wid)["state"], "blocked")
        d.gpu.start.assert_called_once()

    def test_rework_cannot_bypass_cancelled_dependency(self):
        first = self.submit()
        downstream = self.submit("chain", depends_on=[first])
        self.call("control", project="P1", action="cancel", work_id=first)
        self.tick()
        self.assertEqual(self.inspect(downstream)["state"], "blocked")
        try:
            child = self.decide(
                downstream,
                "rework",
                request_id="redo",
                prompt="retry",
                effort="max",
                effort_reason="test",
            )["work_id"]
        except ValueError:
            child = downstream
        self.tick()
        d.cx.run.assert_not_called()
        self.assertEqual(self.inspect(child)["state"], "blocked")

    def test_remote_pid_change_cannot_validate_new_process(self):
        wid = self.launch()
        self.tick()
        d.gpu.status.return_value = dict(state="succeeded", exit_code=0, pid=999)
        self.tick()
        rec = self.inspect(wid)
        self.assertEqual(rec["state"], "uncertain")
        self.assertEqual(rec["confirmed_pid"], 321)
        d.gpu.fetch.assert_not_called()
        d.gpu.start.assert_called_once()

    def test_rework_preserves_previous_workspace(self):
        wid = self.submit(sandbox="workspace-write", files=["entry.py"])
        self.tick()
        first = Path(self.inspect(wid)["cwd"]) / "entry.py"
        first.write_text("reviewed contents")
        new = self.decide(
            wid, "rework", request_id="edit", prompt="edit", effort="xhigh", effort_reason="test"
        )["work_id"]
        latest = Path(self.inspect(new)["cwd"]) / "entry.py"
        latest.write_text("changed")
        frozen = Path(self.inspect(wid)["frozen_workspace"]) / "entry.py"
        self.assertEqual(frozen.read_text(), "reviewed contents")
        self.assertEqual((self.root / "entry.py").read_text(), "# test fixture only")


if __name__ == "__main__":
    unittest.main()

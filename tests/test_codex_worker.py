"""Offline regression tests. No Codex processes, projects or model calls."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from labbaton import codex_worker as cw

THREAD = "00000000-0000-7000-8000-000000000001"
OTHER = "00000000-0000-7000-8000-000000000002"
MODEL = "mock-model"


def event(method, **params):
    return {"method": method, "params": dict(threadId=THREAD, **params)}


def finish(status="completed"):
    return event("turn/completed", turn={"id": "T", "status": status, "items": []})


def answer():
    return event(
        "item/completed",
        turnId="T",
        item={"type": "agentMessage", "id": "A", "phase": "final_answer", "text": "report"},
    )


class Fixture:
    def __init__(self):
        self.events = [answer(), finish()]
        self.calls = []
        self.efforts = ["medium", "high"]
        self.sandbox = {"type": "readOnly", "networkAccess": False}

    def mcp(self, cwd):
        return []

    def req(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method in ("thread/start", "thread/resume"):
            return {
                "model": MODEL,
                "modelProvider": "openai",
                "approvalPolicy": "never",
                "reasoningEffort": "high",
                "sandbox": self.sandbox,
                "thread": {"id": THREAD},
                "cwd": params["cwd"],
            }
        if method == "turn/start":
            return {"turn": {"id": "T"}}
        if method == "turn/interrupt":
            return {}
        if method == "model/list":
            if not params:
                return {"nextCursor": "2", "data": []}
            return {
                "data": [
                    {
                        "model": MODEL,
                        "supportedReasoningEfforts": [{"reasoningEffort": x} for x in self.efforts],
                    }
                ]
            }
        raise AssertionError("unexpected RPC " + method)

    caps = cw._Server.caps

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class CodexWorkerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        home = Path(self.dir.name, "home")
        home.mkdir()
        isolated = patch.dict(os.environ, HOME=str(home), CODEX_HOME=str(home / "codex"))
        isolated.start()
        self.addCleanup(isolated.stop)
        prevent = patch.object(
            cw.subprocess, "Popen", side_effect=AssertionError("unexpected process")
        )
        self.spawn = prevent.start()
        self.addCleanup(prevent.stop)
        self.server = Fixture()
        self.policy = {"model": MODEL, "backend": "codex"}
        self.task = {
            "prompt": "test",
            "cwd": self.dir.name,
            "effort": "high",
            "effort_reason": "test",
            "sandbox": "read-only",
        }
        self.cancel = threading.Event()
        self.logs = []

    def invoke(self, **overrides):
        with (
            patch.object(cw, "_Server", return_value=self.server),
            patch.object(cw.shutil, "which", return_value="/mock/codex"),
        ):
            return cw.run(
                self.policy,
                dict(self.task, **overrides),
                lambda e, d: self.logs.append((e, d)),
                self.cancel,
            )

    def test_explicit_every_turn(self):
        self.assertEqual(self.invoke()["text"], "report")
        (_, p), (_, t) = self.server.calls[-2:]
        self.assertEqual((p["model"], p["config"]["model_reasoning_effort"]), (MODEL, "high"))
        self.assertEqual((t["model"], t["effort"]), (MODEL, "high"))
        self.assertEqual(t["approvalPolicy"], "never")
        self.assertEqual(t["sandboxPolicy"], self.server.sandbox)
        self.assertEqual([x[0] for x in self.logs], ["thread", "turn"])
        self.assertNotIn("report", str(self.logs))

    def test_resume_exact_thread(self):
        self.invoke(thread_id=THREAD)
        self.assertEqual(self.server.calls[-2][0], "thread/resume")
        self.assertEqual(self.server.calls[-2][1]["threadId"], THREAD)
        with self.assertRaises(RuntimeError):
            self.invoke(thread_id=OTHER)

    def test_bad_parameters_rejected_before_connection(self):
        for bad in (
            {"effort_reason": " "},
            {"effort": ""},
            {"effort": "ultra"},
            {"model": "override"},
            {"sandbox": "danger-full-access"},
            {"cwd": "/"},
        ):
            with self.assertRaises(ValueError):
                self.invoke(**bad)
        self.assertFalse(self.server.calls)

    def test_no_fallback(self):
        self.server.efforts = ["low", "ultra", "persistent"]
        self.assertEqual(self.server.caps(self.policy)["efforts"], ["low"])
        with self.assertRaises(RuntimeError):
            self.invoke()
        self.policy["model"] = "unlisted"
        with self.assertRaises(RuntimeError):
            self.invoke()
        self.assertTrue(all(k == "model/list" for k, _ in self.server.calls))

    def test_sandbox_violation(self):
        for field in (
            {"networkAccess": True},
            {"writableRoots": ["/tmp"]},
            {"type": "dangerFullAccess"},
        ):
            self.server.sandbox = {"type": "readOnly", "networkAccess": False}
            self.server.sandbox.update(field)
            with self.assertRaises(RuntimeError):
                self.invoke()
        self.assertNotIn("turn/start", [k for k, _ in self.server.calls])

    def test_model_reroute_quarantined(self):
        self.server.events.insert(
            0, event("model/rerouted", fromModel=MODEL, toModel="other", reason="mock", turnId="T")
        )
        with self.assertRaises(RuntimeError):
            self.invoke()
        self.assertEqual(self.logs[-1][0], "rerouted")
        self.assertEqual(self.server.calls[-1][0], "turn/interrupt")

    def test_failure_after_message(self):
        self.server.events[-1] = finish("failed")
        with self.assertRaises(RuntimeError):
            self.invoke()

    def test_no_commentary_as_final(self):
        self.server.events[0]["params"]["item"]["phase"] = "commentary"
        with self.assertRaises(RuntimeError):
            self.invoke()

    def test_cancel_before_start(self):
        self.cancel.set()
        with self.assertRaises(RuntimeError):
            self.invoke()
        self.assertEqual(self.server.calls, [])

    def test_late_answer_cancelled(self):
        def collect(*_args):
            self.cancel.set()
            return "late"

        with patch.object(cw, "_collect", side_effect=collect), self.assertRaises(RuntimeError):
            self.invoke()
        self.assertEqual(self.server.calls[-1][0], "turn/interrupt")

    def test_demo_has_no_subprocess(self):
        policy = {"backend": "demo", "model": "demo"}

        def emit(event, data):
            self.logs.append((event, data))

        with patch.object(cw.shutil, "which", side_effect=AssertionError("demo looked for a CLI")):
            info = cw.capabilities(policy)
            self.assertEqual(info["model"], "demo")
            self.assertIn("high", info["efforts"])
            a = cw.run(policy, self.task, emit, self.cancel)
            b = cw.run(policy, dict(self.task, thread_id=a["thread_id"]), emit, self.cancel)
        self.assertEqual(a["thread_id"], b["thread_id"])
        self.assertNotEqual(a["turn_id"], b["turn_id"])
        self.assertEqual(a["model"], "demo")
        self.assertIn("offline demo", a["text"])
        self.assertIn(self.task["prompt"], a["text"])
        self.assertEqual([x[0] for x in self.logs], ["thread", "turn"] * 2)
        self.spawn.assert_not_called()

    def test_invalid_backend_or_model_fails_closed(self):
        for config in (
            {},
            {"backend": "demo-typo"},
            {"backend": "codex", "model": ""},
            {"backend": "codex", "model": "demo"},
        ):
            with self.assertRaises(ValueError):
                cw.capabilities(config)
        self.spawn.assert_not_called()

    def test_missing_cli_and_relative_paths_fail(self):
        with patch.object(cw.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "CLI not found"):
                cw.capabilities(self.policy)
            with self.assertRaisesRegex(ValueError, "Relative"):
                cw.capabilities(dict(self.policy, codex_bin="./project/codex"))
        self.spawn.assert_not_called()

    def test_override_executable(self):
        with (
            patch.object(cw, "_Server", return_value=self.server) as server,
            patch.object(cw.shutil, "which", return_value="/mock/custom") as resolve,
        ):
            cw.capabilities(dict(self.policy, codex_bin="/mock/custom"))
            resolve.assert_called_once_with("/mock/custom")
            self.assertEqual(server.call_args.args[0], "/mock/custom")

    def test_mcp_still_enabled_fails_closed(self):
        self.server.mcp = Mock(return_value=["other"])
        with self.assertRaisesRegex(RuntimeError, "MCP servers remain enabled"):
            self.invoke()
        self.assertEqual(self.server.calls, [])

    def test_settings_change_aborts(self):
        self.server.events.insert(
            0, event("thread/settings/updated", threadSettings={"model": MODEL, "effort": "low"})
        )
        with self.assertRaisesRegex(RuntimeError, "effort changed"):
            self.invoke()
        self.assertEqual(self.server.calls[-1][0], "turn/interrupt")

    def test_disabled_integrations_must_be_confirmed(self):
        cfg = {
            "web_search": "disabled",
            "features": {name: False for name in cw._DISABLED},
            "mcp_servers": {"enabled-tool": {}, "other": {"enabled": False}},
        }
        srv = Mock()
        srv.req.return_value = {"config": cfg}
        self.assertEqual(cw._Server.mcp(srv, self.dir.name), ["enabled-tool"])
        cfg["features"]["hooks"] = True
        with self.assertRaises(RuntimeError):
            cw._Server.mcp(srv, self.dir.name)

    def test_user_approval_requests_are_denied(self):
        server = object.__new__(cw._Server)
        server.buf = bytearray(b'{"id":1,"method":"approval/request"}\n')
        server.send = Mock()
        server.cancel = self.cancel
        with self.assertRaisesRegex(RuntimeError, "denied"):
            server.next(float("inf"))
        self.assertEqual(server.send.call_args.args[0]["error"]["code"], -32601)

    def test_workspace_excludes_temporary_roots(self):
        self.server.sandbox = {
            "type": "workspaceWrite",
            "networkAccess": False,
            "excludeSlashTmp": True,
            "excludeTmpdirEnvVar": False,
        }
        with self.assertRaisesRegex(RuntimeError, "temporary paths"):
            self.invoke(sandbox="workspace-write")
        self.server.sandbox["excludeTmpdirEnvVar"] = True
        self.assertEqual(self.invoke(sandbox="workspace-write")["text"], "report")


if __name__ == "__main__":
    unittest.main()

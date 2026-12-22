"""Integration tests use a temporary home. All network and host calls are replaced."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from labbaton import antigravity as ag
from labbaton import notify


def post(name, args):
    return {
        "toolCall": {"name": name, "args": args},
        "hookEventName": "PostToolUse",
        "rootConversationId": "root-1",
        "conversationId": "child-1",
        "result": "raw results",
        "lastUserInput": "private",
    }


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "notify"
        self.root.mkdir()
        state = patch.object(notify, "STATE", self.root)
        state.start()
        self.addCleanup(state.stop)

    def test_exact_matching(self):
        args = {"request_id": "X", "prompt": "private"}
        lazy = {"ServerName": "labbaton", "ToolName": "submit_task", "Arguments": json.dumps(args)}
        expected = {"request_id": "X", "conversation_id": "root-1"}
        self.assertEqual(notify.extract(post("call_mcp_tool", lazy)), expected)
        self.assertEqual(notify.extract(post("mcp_labbaton_run_experiment", args)), expected)
        self.assertIsNone(notify.extract(post("mcp_labbaton_bad", args)))
        self.assertIsNone(notify.extract(post("call_mcp_tool", dict(lazy, ServerName="other"))))
        self.assertIsNone(notify.extract(dict(post("call_mcp_tool", lazy), error="failure")))

    def test_rework_binding(self):
        args = {"request_id": "r2", "verdict": "rework"}
        expected = {"request_id": "r2", "conversation_id": "root-1"}
        self.assertEqual(notify.extract(post("mcp_labbaton_decide", args)), expected)
        lazy = {"ServerName": "labbaton", "ToolName": "decide", "Arguments": args}
        self.assertEqual(notify.extract(post("call_mcp_tool", lazy)), expected)
        args["verdict"] = "accept"
        self.assertIsNone(notify.extract(post("call_mcp_tool", lazy)))
        self.assertIsNone(notify.extract(post("mcp_labbaton_decide", args)))
        self.assertEqual(
            notify.extract(post("mcp_labbaton_prepare_experiment", {"request_id": "r2"})), expected
        )

    def test_bind_offline(self):
        payload = post("mcp_labbaton_project_register", {"request_id": "x"})
        with (
            patch("sys.stdin", io.StringIO(json.dumps(payload))),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr"),
            patch.object(notify, "call", side_effect=RuntimeError("offline")),
        ):
            notify.hook()
        self.assertEqual(stdout.getvalue(), "{}\n")
        file = next(self.root.glob("bind*.json"))
        self.assertEqual(
            json.loads(file.read_text()), {"request_id": "x", "conversation_id": "root-1"}
        )
        with patch.object(notify, "call", return_value={"ok": True}) as rpc:
            notify.retry_bindings()
            rpc.assert_called_once_with("bind", {"request_id": "x", "conversation_id": "root-1"})
        self.assertFalse(file.exists())

    def test_notification_recovery(self):
        records = {
            "items": [
                {"conversation_id": "c", "event_id": 1, "project": "p"},
                {"conversation_id": "c", "event_id": 2, "project": "p"},
                {"conversation_id": "--help", "event_id": 3, "project": "p"},
            ]
        }
        with (
            patch.object(notify, "send", side_effect=OSError),
            patch.object(notify, "call", return_value=records) as rpc,
            patch("sys.stdout"),
        ):
            notify.Pump().step()
            rpc.assert_called_once_with("notifications", {})
        with (
            patch.object(notify, "send") as msg,
            patch.object(notify, "call", side_effect=[records, RuntimeError()]),
        ):
            with self.assertRaises(RuntimeError):
                notify.Pump().step()
            msg.assert_called_once_with("c", [1, 2], "p")
        with (
            patch.object(notify, "send") as msg,
            patch.object(
                notify, "call", side_effect=[{"ok": True}, {"ok": True}, {"items": []}]
            ) as rpc,
        ):
            notify.Pump().step()
            msg.assert_not_called()
            self.assertEqual(
                rpc.call_args_list,
                [
                    call("sent", {"event_id": 1}),
                    call("sent", {"event_id": 2}),
                    call("notifications", {}),
                ],
            )

    def test_fixed_message(self):
        with patch("shutil.which", return_value="agentapi"), patch("subprocess.run") as run:
            notify.send("test", [9], "p: injected\n")
            args = run.call_args.args[0]
            self.assertEqual(args[:3], ["agentapi", "send-message", "test"])
            self.assertNotIn("injected", args[3])


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "settings"
        self.root.mkdir()
        self.state = Path(tmp.name) / "state with space"
        self.state.mkdir()
        (self.state / "policy.json").write_text("{}")
        settings = patch.multiple(ag, ROOT=self.root, HOME=self.state)
        settings.start()
        self.addCleanup(settings.stop)

    def test_opt_in_and_removal(self):
        old = {
            ag.APP_FILE: {"sidecars": {"xyz": {"enabled": False}}, "plugins": {"kept": True}},
            ag.HOOKS_FILE: {"existing": {"PreInvocation": []}},
            ag.MCP_FILE: {"mcpServers": {"existing": {"command": "keep"}}},
        }
        for key, data in old.items():
            (self.root / key).write_text(json.dumps(data))
        receipt = ag.configure("install")
        self.assertEqual(set(receipt["changes"]), {ag.MCP_FILE, ag.SKILL_FILE})
        self.assertTrue(receipt["mcp"] and receipt["skill"])
        self.assertFalse(receipt["notifications"])
        cfg = json.loads((self.root / ag.MCP_FILE).read_bytes())
        self.assertEqual(cfg["mcpServers"]["labbaton"]["env"]["LABBATON_HOME"], str(self.state))
        receipt = ag.configure("install", notifications=True)
        self.assertTrue(receipt["notifications"])
        self.assertEqual(
            json.loads((Path(receipt["backup"]) / ag.APP_FILE).read_bytes()), old[ag.APP_FILE]
        )
        self.assertFalse(ag.configure("install")["changes"])
        self.assertTrue(ag.configure("status")["notifications"])
        ag.configure("remove")
        self.assertEqual({p.name for p in self.root.iterdir() if p.is_file()}, set(old))
        for key, data in old.items():
            self.assertEqual(json.loads((self.root / key).read_bytes()), data)
        self.assertFalse((self.root / ag.SIDECAR_FILE).exists())
        self.assertFalse((self.root / ag.SKILL_FILE).exists())
        self.assertFalse(ag.configure("remove")["changes"])

    def test_disable_persists(self):
        ag.configure("install", True)
        path = self.root / ag.APP_FILE
        doc = json.loads(path.read_bytes())
        doc["sidecars"][ag.EVENTS]["enabled"] = False
        path.write_text(json.dumps(doc))
        self.assertFalse(ag.configure("install")["notifications"])
        ag.configure("remove")
        self.assertFalse(path.exists())

    def test_collision_prevents_all_changes(self):
        (self.root / ag.HOOKS_FILE).write_text(json.dumps({ag.EVENTS: {"enabled": False}}))
        with self.assertRaises(RuntimeError):
            ag.configure("install", True)
        self.assertFalse((self.root / ag.MCP_FILE).exists())
        self.assertFalse((self.state / "antigravity.json").exists())

    def test_preserve_manual_edits(self):
        ag.configure("install")
        edited = self.root / ag.SKILL_FILE
        edited.write_text("custom")
        for action in ("install", "remove"):
            with self.assertRaises(RuntimeError):
                ag.configure(action)
        self.assertEqual(edited.read_text(), "custom")

    def test_rollback_on_write_error(self):
        real = ag._write

        def fail(path, data):
            if path == self.root / ag.HOOKS_FILE:
                raise OSError("test interruption")
            real(path, data)

        with patch.object(ag, "_write", side_effect=fail), self.assertRaises(OSError):
            ag.configure("install", True)
        self.assertFalse([p for p in self.root.rglob("*") if p.is_file()])

    def test_initialization_required(self):
        (self.state / "policy.json").unlink()
        with self.assertRaises(ValueError):
            ag.configure("install")
        self.assertFalse(ag.configure("status")["managed"])


if __name__ == "__main__":
    unittest.main()

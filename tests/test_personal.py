"""Desktop identity, local skill and language tests. No network or desktop processes."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from labbaton import __version__, desktop, mcp_bridge, notify
from labbaton import antigravity as ag


class PersonalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.data = base / "state"
        self.root = base / "settings"
        self.private = self.data / "personal"
        self.private.mkdir(parents=True, mode=0o700)
        self.root.mkdir()
        (self.data / "policy.json").write_text("{}")
        self.profile = self.private / "desktop.json"
        self.skill = self.private / "SKILL.md"
        self.names = {
            "server_name": "science_team",
            "skill_name": "lab-plan",
            "events_name": "lab-alerts",
            "language": "zh-CN",
        }
        self.profile.write_text(json.dumps(self.names))
        for mock in (
            patch.multiple(ag, HOME=self.data, ROOT=self.root),
            patch.object(notify, "STATE", self.data / "notify"),
            patch.object(mcp_bridge, "HOME", self.data),
            patch("subprocess.Popen", side_effect=AssertionError("unexpected external process")),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def json(self, name):
        return json.loads((self.root / name).read_bytes())

    def test_custom_registration_and_raw_skill(self):
        content = '---\nname: "lab-plan"\ndescription: Check evidence\n---\n研究规则\n'.encode()
        self.skill.write_bytes(content)
        self.assertTrue(ag.configure("install", notifications=True)["notifications"])
        self.assertEqual(self.json(ag.MCP_FILE)["mcpServers"].keys(), {"science_team"})
        self.assertEqual((self.root / "skills/lab-plan/SKILL.md").read_bytes(), content)
        self.assertEqual(self.json(ag.APP_FILE)["sidecars"], {"lab-alerts": {"enabled": True}})
        side = self.json("sidecars/lab-alerts/sidecar.json")
        self.assertIn("通知", side["display_name"])
        self.assertEqual(side["env"]["LABBATON_HOME"], str(self.data))
        matcher = self.json(ag.HOOKS_FILE)["lab-alerts"]["PostToolUse"][0]["matcher"]
        self.assertTrue(re.fullmatch(matcher, "mcp_science_team_submit_task"))
        self.assertTrue(re.fullmatch(matcher, "call_mcp_tool"))
        self.assertFalse(re.fullmatch(matcher, "mcp_labbaton_submit_task"))
        self.assertTrue(ag.configure("status")["skill"])
        self.assertFalse(ag.configure("install", notifications=True)["changes"])
        self.assertFalse(ag.configure("remove")["managed"])
        self.assertFalse(any(f.is_file() for f in self.root.rglob("*")))
        self.assertEqual(self.skill.read_bytes(), content)

    def test_builtin_skill_tracks_names_without_override(self):
        ag.configure("install")
        text = (self.root / "skills/lab-plan/SKILL.md").read_text()
        self.assertIn("name: lab-plan\n", text)
        self.assertIn("`science_team` MCP", text)

    def test_name_change_requires_remove_using_saved_names(self):
        ag.configure("install", True)
        self.profile.write_text('{"server_name":"different"}')
        with self.assertRaises(RuntimeError):
            ag.configure("install")
        self.assertIn("science_team", self.json(ag.MCP_FILE)["mcpServers"])
        self.assertFalse(ag.configure("remove")["managed"])
        self.assertFalse((self.root / "skills/lab-plan/SKILL.md").exists())
        self.assertFalse((self.root / "sidecars/lab-alerts/sidecar.json").exists())
        ag.configure("install")
        self.assertEqual(self.json(ag.MCP_FILE)["mcpServers"].keys(), {"different"})

    def test_loading_and_bridge(self):
        self.assertEqual(desktop.load(self.data), self.names)
        info = mcp_bridge.handle("initialize", {})["serverInfo"]
        self.assertEqual(info, {"name": "science_team", "version": __version__})
        self.profile.unlink()
        self.assertEqual(mcp_bridge.handle("initialize", {})["serverInfo"]["name"], "labbaton")
        self.assertEqual(desktop.load(self.data)["language"], "en")

    def test_language_refresh_and_removal_without_profile(self):
        ag.configure("install", True)
        self.profile.write_text(json.dumps({**self.names, "language": "en"}))
        self.assertFalse(ag.configure("status")["notifications"])
        self.assertTrue(ag.configure("install")["notifications"])
        side = self.json("sidecars/lab-alerts/sidecar.json")
        self.assertEqual(side["display_name"], "LabBaton notifications")
        self.profile.unlink()
        self.assertFalse(ag.configure("remove")["managed"])
        self.assertFalse(any(f.is_file() for f in self.root.rglob("*")))

    def test_direct_and_lazy_matching(self):
        def match(tool, args):
            return notify.extract(
                {
                    "hookEventName": "PostToolUse",
                    "rootConversationId": "parent",
                    "toolCall": {"name": tool, "args": args},
                }
            )

        arg = {"request_id": "job1"}
        lazy = {"ServerName": "science_team", "ToolName": "submit_task", "Arguments": arg}
        expected = {"request_id": "job1", "conversation_id": "parent"}
        self.assertEqual(match("call_mcp_tool", lazy), expected)
        self.assertEqual(match("mcp_science_team_submit_task", arg), expected)
        self.assertIsNone(match("mcp_labbaton_submit_task", arg))
        self.assertIsNone(match("call_mcp_tool", dict(lazy, ServerName="other")))

    def test_chinese_notification_filters_untrusted_project(self):
        with patch("shutil.which", return_value="agentapi"), patch("subprocess.run") as run:
            notify.send("parent", [11, 12], "spoof\n")
        msg = run.call_args.args[0][-1]
        self.assertNotIn("spoof", msg)
        self.assertIn("science_team", msg)
        self.assertIn("待处理事件 11, 12", msg)

    def test_existing_unmanaged_name(self):
        path = self.root / ag.MCP_FILE
        old = '{"mcpServers":{"science_team":{"command":"other"}}}'
        path.write_text(old)
        with self.assertRaises(RuntimeError):
            ag.configure("install", True)
        self.assertEqual(path.read_text(), old)
        self.assertFalse((self.data / "antigravity.json").exists())

    def test_invalid_profiles(self):
        for changed in (
            {"server_name": "bad.name"},
            {"server_name": "a" * 64},
            {"server_name": "a.*"},
            {"server_name": "--flag"},
            {"skill_name": ".."},
            {"skill_name": "escape/file"},
            {"events_name": "a/b"},
            {"language": "zh"},
            {"extra": "unexpected"},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.profile.write_text(json.dumps(changed))
                ag.configure("install", True)
        self.profile.write_text('{"language":"en","language":"zh-CN"}')
        with self.assertRaises(ValueError):
            ag.configure("install", True)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrong_skill_name(self):
        for text in (
            "missing front matter",
            "---\nname: wrong\n---\n",
            "---\nname: lab-plan\nname: other\n---\n",
        ):
            self.skill.write_text(text)
            with self.assertRaises(ValueError):
                ag.configure("install", True)
        self.assertFalse((self.root / ag.MCP_FILE).exists())

    def test_linked_sources_and_destination(self):
        target = self.data / "outside"
        target.write_text("{}")
        self.skill.symlink_to(target)
        with self.assertRaises(RuntimeError):
            ag.configure("install")
        self.skill.unlink()
        self.profile.unlink()
        self.profile.hardlink_to(target)
        with self.assertRaises(RuntimeError):
            desktop.load(self.data)
        self.profile.unlink()
        self.profile.symlink_to(target)
        with self.assertRaises(RuntimeError):
            desktop.load(self.data)
        self.profile.unlink()
        self.private.rmdir()
        self.private.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            desktop.load(self.data)
        self.private.unlink()
        (self.root / "skills").symlink_to(self.data, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            ag.configure("install")
        self.assertFalse((self.root / ag.MCP_FILE).exists())

    def test_private_skill_updates_only_from_managed_copy(self):
        ag.configure("install")
        installed = self.root / "skills/lab-plan/SKILL.md"
        raw = "---\nname: lab-plan\n---\nPrivate instructions\n"
        self.skill.write_text(raw)
        self.assertFalse(ag.configure("status")["skill"])
        self.assertTrue(ag.configure("install")["skill"])
        self.assertEqual(installed.read_text(), raw)
        installed.write_text("manual edit")
        with self.assertRaises(RuntimeError):
            ag.configure("install")


if __name__ == "__main__":
    unittest.main()

"""Install a local Antigravity MCP server and skill, with opt-in notifications."""

import datetime
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

from . import desktop
from .config import HOME
from .notify import TOOLS

NAME = desktop.DEFAULT_NAMES["server_name"]
EVENTS = desktop.DEFAULT_NAMES["events_name"]
SKILL = Path(__file__).with_name("SKILL.md")
ROOT = Path.home() / ".gemini" / "config"
MCP_FILE = "mcp_config.json"
SKILL_FILE = f"skills/{NAME}/SKILL.md"
HOOKS_FILE = "hooks.json"
SIDECAR_FILE = f"sidecars/{EVENTS}/sidecar.json"
APP_FILE = "config.json"


def _skill(names):
    raw = desktop.personal_file(HOME, "SKILL.md")
    if raw is None:
        text = SKILL.read_text(encoding="utf-8")
        text = text.replace("name: labbaton\n", f"name: {names['skill_name']}\n", 1)
        return text.replace("`labbaton` MCP", f"`{names['server_name']}` MCP").encode()
    lines = raw.decode("utf-8-sig").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("personal/SKILL.md needs YAML front matter")
    header = lines[1 : lines.index("---", 1)]
    keys = [line.partition(":")[2].strip() for line in header if re.match(r"^name\s*:", line)]
    name = names["skill_name"]
    if len(keys) != 1 or keys[0] not in (name, f'"{name}"', f"'{name}'"):
        raise ValueError("personal/SKILL.md name must match skill_name")
    return raw


def _encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def _load(raw):
    obj = json.loads(raw, object_pairs_hook=desktop.unique_keys)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object in Antigravity settings")
    return obj


def _read(path):
    if ROOT in path.parents and (
        ROOT.parent.is_symlink()
        or any(x.is_symlink() for x in path.parents if x == ROOT or ROOT in x.parents)
    ):
        raise RuntimeError("Unexpected linked Antigravity settings directory")
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise RuntimeError(f"Expected a regular, unlinked settings file: {path.name}")
    return path.read_bytes() if path.exists() else None


def _write(path, raw):
    if raw is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name, path)


def _settings(names, language, skill_file, sidecar_file, remove):
    zh = language == "zh-CN"
    server = names["server_name"]
    env = {"LABBATON_HOME": str(HOME)}
    cmd = [sys.executable, "-I", "-m", "labbaton.notify"]
    hook = shlex.join(["env", f"LABBATON_HOME={HOME}", *cmd, "hook"])
    tools = "|".join(sorted(TOOLS))
    return {
        MCP_FILE: {
            "command": sys.executable,
            "args": ["-I", "-m", "labbaton", "mcp"],
            "env": env,
            "eager": True,
        },
        skill_file: None if remove else _skill(names),
        sidecar_file: _encode(
            {
                "display_name": "LabBaton 通知" if zh else "LabBaton notifications",
                "description": "把待处理任务的事件编号发送到原会话。"
                if zh
                else "Deliver pending event IDs to the originating conversation.",
                "command": cmd[0],
                "args": [*cmd[1:], "worker"],
                "env": env,
                "restart_policy": "always",
            }
        ),
        HOOKS_FILE: {
            "PostToolUse": [
                {
                    "matcher": f"^(call_mcp_tool|mcp_{server}_({tools}))$",
                    "hooks": [{"type": "command", "command": hook, "timeout": 8}],
                }
            ]
        },
        APP_FILE: {"enabled": True},
    }


def _part(key, raw, sections):
    if raw is None or key not in sections:
        return raw
    section, name = sections[key]
    doc = _load(raw)
    mapping = doc.get(section, {}) if section else doc
    if not isinstance(mapping, dict) or (name in mapping and not isinstance(mapping[name], dict)):
        raise ValueError(f"Unexpected JSON structure in {key}")
    return mapping.get(name)


def _digest(part):
    if not isinstance(part, bytes):
        part = json.dumps(part, sort_keys=True).encode()
    return hashlib.sha256(part).hexdigest()


def _merge(key, raw, desired, meta, sections):
    if key not in sections:
        return desired
    section, name = sections[key]
    doc = {} if raw is None else _load(raw)
    mapping = doc.setdefault(section, {}) if section else doc
    if desired is None:
        mapping.pop(name, None)
        if section and not mapping and not meta["had_section"]:
            doc.pop(section)
        if not doc and not meta["had_file"]:
            return None
    else:
        mapping[name] = desired
    return _encode(doc)


def _apply(changes, before):
    """Keep local backups private. Restore only our own writes on partial failure."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = HOME / "integration-backups" / stamp
    if backup.parent.is_symlink():
        raise RuntimeError("Refusing to back up into a linked directory")
    backup.mkdir(mode=0o700, parents=True, exist_ok=False)
    for path in changes:
        if before[path] is not None:
            _write(backup / path.name, before[path])
    _write(backup / "files.json", _encode({str(p): before[p] is not None for p in changes}))
    applied = []
    try:
        for path, raw in changes.items():
            if _read(path) != before[path]:
                raise RuntimeError("Antigravity settings changed during installation. Retry.")
            _write(path, raw)
            applied.append(path)
    except Exception:
        for path in reversed(applied):
            if _read(path) == changes[path]:
                _write(path, before[path])
        raise
    return str(backup)


def configure(action: str, notifications: bool = False) -> dict:
    """Merge managed entries. Re-installation never disables existing notifications."""
    if action not in ("install", "status", "remove"):
        raise ValueError("Expected install, status or remove")
    if notifications and action != "install":
        raise ValueError("Notifications can only be enabled during installation")
    if action == "install" and not (HOME / "policy.json").is_file():
        raise ValueError("Initialize LabBaton before installing the Antigravity integration")
    if HOME.is_symlink():
        raise RuntimeError("Use a private state directory without a symbolic link")
    receipt = HOME / "antigravity.json"
    previous = _read(receipt)
    managed = _load(previous) if previous is not None else {}
    # Pre-customization receipts always used the default registration.
    registered = desktop.validate_names(managed.get(MCP_FILE, {}).get("registration", {}))
    if action == "remove":
        names, language = registered, "en"
    else:
        names = desktop.load(HOME)
        language = names.pop("language")
        if managed and names != registered:
            raise RuntimeError("Registration names changed. Remove the old integration first.")
    skill_file = f"skills/{names['skill_name']}/SKILL.md"
    sidecar_file = f"sidecars/{names['events_name']}/sidecar.json"
    sections = {
        MCP_FILE: ("mcpServers", names["server_name"]),
        HOOKS_FILE: (None, names["events_name"]),
        APP_FILE: ("sidecars", names["events_name"]),
    }
    desired = _settings(names, language, skill_file, sidecar_file, action == "remove")
    before = {receipt: previous}
    changes = {}
    keys = list(desired)
    if action == "remove":
        keys.reverse()
    if action != "status":
        for key in keys:
            meta = managed.get(key)
            if meta is None and (
                action == "remove" or (key not in (MCP_FILE, skill_file) and not notifications)
            ):
                continue
            path = ROOT / key
            raw = before[path] = _read(path)
            part = _part(key, raw, sections)
            if part is not None:
                # The desktop app can toggle this flag independently.
                toggled = (
                    key == APP_FILE and set(part) == {"enabled"} and type(part["enabled"]) is bool
                )
                if meta is None or (not toggled and _digest(part) != meta["digest"]):
                    raise RuntimeError(
                        f"Unmanaged or edited LabBaton entry in {key}. No changes made."
                    )
            if action == "remove":
                del managed[key]
                if part is None:
                    continue
                value = None
            else:
                if meta is None:
                    section = sections.get(key, (None, None))[0]
                    meta = managed[key] = {
                        "had_file": raw is not None,
                        "had_section": bool(section and raw is not None and section in _load(raw)),
                    }
                if key == MCP_FILE and names != desktop.DEFAULT_NAMES:
                    meta["registration"] = names
                value = desired[key]
                if key == APP_FILE and not notifications:
                    # Preserve a manual disable, even when upgrading the integration.
                    if part is None:
                        continue
                    value = part
                meta["digest"] = _digest(value)
                if part == value:
                    continue
            changes[path] = _merge(key, raw, value, meta, sections)
        new_receipt = _encode(managed) if managed else None
        if new_receipt != previous:
            changes[receipt] = new_receipt
    backup = _apply(changes, before) if changes else None

    # Describe the files on disk. A matching registration cannot prove that the
    # app has reloaded its settings or that its Sidecar is running.
    def matches(key):
        if key not in managed:
            return False
        return _part(key, _read(ROOT / key), sections) == desired[key]

    if action == "remove":
        for key in (sidecar_file, skill_file):
            if ROOT / key in changes:
                try:
                    (ROOT / key).parent.rmdir()
                except OSError:
                    pass
    return {
        "mcp": matches(MCP_FILE),
        "skill": matches(skill_file),
        "notifications": all(matches(k) for k in (HOOKS_FILE, sidecar_file, APP_FILE)),
        "managed": bool(managed),
        "changes": [str(p.relative_to(ROOT)) for p in changes if p != receipt],
        "backup": backup,
    }

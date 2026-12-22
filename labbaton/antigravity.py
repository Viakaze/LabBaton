"""Install a local Antigravity MCP server and skill, with opt-in notifications."""

import datetime
import hashlib
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

from .config import HOME
from .notify import TOOLS

NAME = "labbaton"
EVENTS = "labbaton-events"
SKILL = Path(__file__).with_name("SKILL.md")
ROOT = Path.home() / ".gemini" / "config"
MCP_FILE = "mcp_config.json"
SKILL_FILE = f"skills/{NAME}/SKILL.md"
HOOKS_FILE = "hooks.json"
SIDECAR_FILE = f"sidecars/{EVENTS}/sidecar.json"
APP_FILE = "config.json"
SECTIONS = {
    MCP_FILE: ("mcpServers", NAME),
    HOOKS_FILE: (None, EVENTS),
    APP_FILE: ("sidecars", EVENTS),
}


def _encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate key in Antigravity JSON: {key}")
        result[key] = value
    return result


def _load(raw):
    obj = json.loads(raw, object_pairs_hook=_object)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object in Antigravity settings")
    return obj


def _read(path):
    if path.is_symlink():
        raise RuntimeError(f"Refusing to edit a symbolic link: {path.name}")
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


def _settings():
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
        SKILL_FILE: SKILL.read_bytes(),
        SIDECAR_FILE: _encode(
            {
                "display_name": "LabBaton notifications",
                "description": "Deliver pending event IDs to the originating conversation.",
                "command": cmd[0],
                "args": [*cmd[1:], "worker"],
                "env": env,
                "restart_policy": "always",
            }
        ),
        HOOKS_FILE: {
            "PostToolUse": [
                {
                    "matcher": f"^(call_mcp_tool|mcp_labbaton_({tools}))$",
                    "hooks": [{"type": "command", "command": hook, "timeout": 8}],
                }
            ]
        },
        APP_FILE: {"enabled": True},
    }


def _part(key, raw):
    if raw is None or key not in SECTIONS:
        return raw
    section, name = SECTIONS[key]
    doc = _load(raw)
    mapping = doc.get(section, {}) if section else doc
    if not isinstance(mapping, dict) or (name in mapping and not isinstance(mapping[name], dict)):
        raise ValueError(f"Unexpected JSON structure in {key}")
    return mapping.get(name)


def _digest(part):
    if not isinstance(part, bytes):
        part = json.dumps(part, sort_keys=True).encode()
    return hashlib.sha256(part).hexdigest()


def _merge(key, raw, desired, meta):
    if key not in SECTIONS:
        return desired
    section, name = SECTIONS[key]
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
    receipt = HOME / "antigravity.json"
    previous = _read(receipt)
    managed = _load(previous) if previous is not None else {}
    desired = _settings()
    before = {receipt: previous}
    changes = {}
    keys = list(desired)
    if action == "remove":
        keys.reverse()
    if action != "status":
        for key in keys:
            meta = managed.get(key)
            if meta is None and (
                action == "remove" or (key not in (MCP_FILE, SKILL_FILE) and not notifications)
            ):
                continue
            path = ROOT / key
            if any(parent.is_symlink() for parent in path.parents if ROOT in parent.parents):
                raise RuntimeError(f"Unexpected linked parent for {key}")
            raw = before[path] = _read(path)
            part = _part(key, raw)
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
                    section = SECTIONS.get(key, (None, None))[0]
                    meta = managed[key] = {
                        "had_file": raw is not None,
                        "had_section": bool(section and raw is not None and section in _load(raw)),
                    }
                value = desired[key]
                if key == APP_FILE and not notifications:
                    # Preserve a manual disable, even when upgrading the integration.
                    if part is None:
                        continue
                    value = part
                meta["digest"] = _digest(value)
                if part == value:
                    continue
            changes[path] = _merge(key, raw, value, meta)
        new_receipt = _encode(managed) if managed else None
        if new_receipt != previous:
            changes[receipt] = new_receipt
    backup = _apply(changes, before) if changes else None

    # Describe the files on disk. A matching registration cannot prove that the
    # app has reloaded its settings or that its Sidecar is running.
    def matches(key):
        if key not in managed:
            return False
        return _part(key, _read(ROOT / key)) == desired[key]

    if action == "remove":
        for key in (SIDECAR_FILE, SKILL_FILE):
            if ROOT / key in changes:
                try:
                    (ROOT / key).parent.rmdir()
                except OSError:
                    pass
    return {
        "mcp": matches(MCP_FILE),
        "skill": matches(SKILL_FILE),
        "notifications": all(matches(k) for k in (HOOKS_FILE, SIDECAR_FILE, APP_FILE)),
        "managed": bool(managed),
        "changes": [str(p.relative_to(ROOT)) for p in changes if p != receipt],
        "backup": backup,
    }

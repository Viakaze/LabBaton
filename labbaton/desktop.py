"""Optional desktop overrides kept entirely in the local state directory."""

import json
import os
import re
import stat

DEFAULT_NAMES = {
    "server_name": "labbaton",
    "skill_name": "labbaton",
    "events_name": "labbaton-events",
}
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")


def personal_file(home, name):
    """Read only regular, single-link files beneath the private personal directory."""
    if name not in ("desktop.json", "SKILL.md"):
        raise ValueError("Unexpected desktop override file")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        # Keep directory descriptors pinned so a replaced link cannot redirect a read.
        root = os.open(home, flags)
        try:
            personal = os.open("personal", flags, dir_fd=root)
        finally:
            os.close(root)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=personal)
        finally:
            os.close(personal)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RuntimeError(f"Cannot safely read personal/{name}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError(f"Expected a regular, unlinked file for personal/{name}")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(fd)


def validate_names(values):
    if not isinstance(values, dict) or values.keys() - DEFAULT_NAMES.keys():
        raise ValueError("Unknown desktop setting")
    names = {**DEFAULT_NAMES, **values}
    for key, value in names.items():
        if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
            raise ValueError(f"Invalid desktop identifier: {key}")
    return names


def load(home) -> dict:
    """Load optional private identifiers and notification language at point of use."""
    raw = personal_file(home, "desktop.json")
    data = json.loads(raw, object_pairs_hook=unique_keys) if raw is not None else {}
    language = data.pop("language", "en") if isinstance(data, dict) else "en"
    if language not in ("en", "zh-CN"):
        raise ValueError("Desktop language must be en or zh-CN")
    return {**validate_names(data), "language": language}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate desktop setting: {key}")
        result[key] = value
    return result

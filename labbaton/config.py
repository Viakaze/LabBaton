"""User-owned settings. No model or remote account is selected at installation."""

import json
import os
import re
from pathlib import Path

HOME = Path(os.environ.get("LABBATON_HOME", "~/.local/share/labbaton")).expanduser()
SOCKET = str(HOME / "control.sock")
DEFAULTS = {
    "backend": "demo",
    "model": "demo",
    "codex_bin": "codex",
    "allow_model_fallback": False,
    "allow_effort_fallback": False,
    "max_concurrent_codex_turns": 2,
    "ssh_host": "",
    "remote_base": "",
    "remote_python": "",
    "gpu_index": 0,
    "min_free_mib": 4096,
}


def validate_location():
    if not HOME.is_absolute() or ".." in HOME.parts:
        raise ValueError("LABBATON_HOME must be an absolute private directory")
    if any(
        (path / ".git").exists() or (path / ".git").is_symlink()
        for path in (HOME.resolve(), *HOME.resolve().parents)
    ):
        raise ValueError("Keep LABBATON_HOME outside Git repositories")
    if (HOME / "REHEARSAL_ONLY").exists():
        raise ValueError("A rehearsal copy cannot be used as live state")
    if HOME.is_symlink() or HOME.resolve() in (Path.home().resolve(), Path("/")):
        raise ValueError("Choose a dedicated LabBaton state directory")
    if HOME.exists() and (
        not HOME.is_dir() or HOME.stat().st_uid != os.getuid() or HOME.stat().st_mode & 0o077
    ):
        raise ValueError("Use a private state directory owned by you with mode 0700")
    for name in (
        "personal",
        "notify",
        "runs",
        "backups",
        "integration-backups",
        "logs",
        "ledger.db",
        "ledger.db-wal",
        "ledger.db-shm",
        "daemon.lock",
        "service.log",
        "control.sock",
    ):
        item = HOME / name
        if item.is_symlink() or (item.is_file() and item.stat().st_nlink != 1):
            raise ValueError("Unexpected link inside private state")
    if len(os.fsencode(SOCKET)) > 102:
        raise ValueError("Unix socket path too long. Set LABBATON_HOME to a shorter private path")


def initialize():
    validate_location()
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = HOME / "policy.json"
    if file.exists():
        policy()
        return file
    if any(HOME.iterdir()):
        raise ValueError("State directory is not empty. Choose a new LABBATON_HOME")
    with file.open("x") as out:
        os.chmod(file, 0o600)
        json.dump(DEFAULTS, out, indent=2)
        out.write("\n")
    return file


def policy():
    path = HOME / "policy.json"
    if not path.is_file() or path.is_symlink():
        raise ValueError("Run labbaton init in this environment first")
    if path.stat().st_nlink != 1 or path.stat().st_uid != os.getuid():
        raise ValueError("Use a private policy file owned by you, without hard links")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict) or loaded.keys() - DEFAULTS.keys():
        raise ValueError("Invalid policy or unknown setting")
    p = {**DEFAULTS, **loaded}
    if p["backend"] not in ("demo", "codex") or any(
        not isinstance(p[k], str)
        for k in ("model", "codex_bin", "ssh_host", "remote_base", "remote_python")
    ):
        raise ValueError("Invalid backend or setting type")
    if not p["model"].strip() or (p["backend"] == "demo") != (p["model"] == "demo"):
        raise ValueError("Use model demo for demo, or an explicit real model for codex")
    if any(p[k] is not False for k in ("allow_model_fallback", "allow_effort_fallback")):
        raise ValueError("Fallback is not supported")
    for k in ("max_concurrent_codex_turns", "gpu_index", "min_free_mib"):
        if type(p[k]) is not int or p[k] < 0:
            raise ValueError("Invalid " + k)
    if not 1 <= p["max_concurrent_codex_turns"] <= 32:
        raise ValueError("Choose between 1 and 32 concurrent turns")
    if p["ssh_host"]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", p["ssh_host"]):
            raise ValueError("Set ssh_host to a configured OpenSSH alias")
        for key in ("remote_base", "remote_python"):
            v = p[key]
            if (
                not v.startswith("/")
                or any(c in ("", ".", "..") for c in v[1:].split("/"))
                or any(ord(c) < 32 for c in v)
            ):
                raise ValueError("Provide a clean absolute path for " + key)
    return p

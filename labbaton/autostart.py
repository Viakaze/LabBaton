"""Optional per-user macOS LaunchAgent for the installed LabBaton daemon."""

import os
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import config

LABEL = "io.labbaton.service"


def _definition():
    home = config.HOME
    logs = home / "logs"
    # A GUI login does not run the user's shell startup files. Do not copy
    # shell variables, authentication material or project paths into the plist.
    search = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [sys.executable, "-I", "-m", "labbaton", "serve"],
            "WorkingDirectory": str(home),
            "EnvironmentVariables": {
                "LABBATON_HOME": str(home),
                "PATH": f"{search}:{Path.home() / '.local/bin'}",
            },
            "RunAtLoad": True,
            # A successful exit via the daemon's idle-only stop RPC must stick.
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": 15,
            "Umask": 0o077,
            "StandardOutPath": str(logs / "service.out.log"),
            "StandardErrorPath": str(logs / "service.err.log"),
        }
    )


def _launchctl(*args):
    result = subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=15)
    if result.returncode:
        if args[0] == "print" and "Could not find service" in result.stderr + result.stdout:
            return None
        raise RuntimeError(
            f"launchctl {args[0]} failed ({result.returncode}). "
            "Check your macOS GUI login and Login Items settings."
        )
    return result.stdout


def _check_file(path):
    """Only accept private regular files. Never follow a log or plist link."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise RuntimeError(f"Unexpected ownership, permissions or link for {path.name}")
    return True


def _prepare_logs():
    logs = config.HOME / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    if logs.is_symlink() or logs.stat().st_uid != os.getuid() or logs.stat().st_mode & 0o077:
        raise RuntimeError("LabBaton needs a private logs directory with mode 0700")
    for name in ("service.out.log", "service.err.log"):
        path = logs / name
        if not _check_file(path):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


@contextmanager
def _idle():
    """Hold the daemon's own lock while unregistering a stopped service."""
    import fcntl

    path = config.HOME / "daemon.lock"
    if not config.HOME.exists():
        yield
        return
    _check_file(path)
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Daemon active. Run labbaton stop when idle and retry.") from None
        yield


def _matches(path, expected):
    if not _check_file(path):
        return False
    if path.read_bytes() != expected:
        raise RuntimeError("Another instance or an edited LaunchAgent owns this plist")
    return True


def _inspect(target, path, installed):
    job = _launchctl("print", target)
    if job is None:
        return False, False
    source = re.search(r"^\s*path = (.+)$", job, re.MULTILINE)
    if not installed or not source or source[1] != str(path):
        raise RuntimeError("Another or unverified LaunchAgent already uses this label")
    state = re.search(r"^\s*state = (.+)$", job, re.MULTILINE)
    stopped = bool(
        state
        and state[1] in ("not running", "waiting")
        and not re.search(r"^\s*pid = \d+", job, re.MULTILINE)
    )
    return True, stopped


def configure(action: str) -> dict:
    """Register at GUI login or unregister after an explicit graceful stop."""
    if action not in ("install", "status", "remove"):
        raise ValueError("Expected install, status or remove")
    if sys.platform != "darwin":
        raise RuntimeError("Autostart requires macOS. Use labbaton start or labbaton serve.")
    config.validate_location()
    if action == "install":
        config.policy()
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    library = Path.home() / "Library"
    agents = library / "LaunchAgents"
    if library.is_symlink() or agents.is_symlink():
        raise RuntimeError("Refusing to manage a linked LaunchAgents directory")
    path = agents / f"{LABEL}.plist"
    expected = _definition()
    installed = _matches(path, expected)
    loaded, stopped = _inspect(target, path, installed)
    changed = False
    if action == "install" and (not loaded or stopped):
        with _idle():
            _prepare_logs()
            if not installed:
                agents.mkdir(parents=True, mode=0o700, exist_ok=True)
                # Publish a complete, private file without replacing a racing edit.
                with tempfile.NamedTemporaryFile(dir=agents) as tmp:
                    tmp.write(expected)
                    tmp.flush()
                    os.link(tmp.name, path)
            elif not _matches(path, expected):
                raise RuntimeError("The LaunchAgent disappeared during installation")
        if loaded:
            _launchctl("kickstart", target)
        else:
            try:
                _launchctl("bootstrap", domain, str(path))
            except (OSError, RuntimeError, subprocess.SubprocessError):
                # Another registration or a timed-out bootstrap may have
                # succeeded. Only undo our own write after confirming absence.
                if (
                    not installed
                    and _launchctl("print", target) is None
                    and _matches(path, expected)
                ):
                    path.unlink()
                raise
        installed = loaded = changed = True
    elif action == "remove" and installed:
        if loaded and not stopped:
            raise RuntimeError("Run labbaton stop when idle and wait for launchd before removal")
        with _idle():
            if not _matches(path, expected) or _inspect(target, path, installed) != (
                loaded,
                stopped,
            ):
                raise RuntimeError("The LaunchAgent changed during removal. Retry when idle.")
            if loaded:
                _launchctl("bootout", target)
            if _matches(path, expected):
                path.unlink()
        installed = loaded = False
        changed = True
    return {
        "label": LABEL,
        "installed": installed,
        "loaded": loaded,
        "changed": changed,
        "plist": str(path),
    }

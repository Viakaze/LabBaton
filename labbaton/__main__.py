"""Small command-line surface shared by the installed command and python -m labbaton."""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import __version__
from .client import call
from .config import HOME, SOCKET, initialize, policy, validate_location


def print_data(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def start():
    validate_location()
    policy()
    try:
        return call("status")
    except (FileNotFoundError, ConnectionRefusedError):
        pass
    if HOME.stat().st_mode & 0o077:
        raise ValueError("Choose a private state directory with mode 0700")
    log = HOME / "service.log"
    with log.open("ab", buffering=0) as writer:
        process = subprocess.Popen(
            [sys.executable, "-I", "-m", "labbaton", "serve"],
            stdin=subprocess.DEVNULL,
            stdout=writer,
            stderr=writer,
            cwd=HOME,
            env={**os.environ, "LABBATON_HOME": str(HOME)},
            start_new_session=True,
            close_fds=True,
        )
    for _ in range(120):
        try:
            return call("status")
        except (FileNotFoundError, ConnectionRefusedError):
            if process.poll() is not None:
                break
            time.sleep(0.1)
    raise RuntimeError(f"Could not start the installed daemon. Inspect {log}")


def stop():
    try:
        result = call("_stop")
    except (FileNotFoundError, ConnectionRefusedError):
        return {"running": False}
    for _ in range(50):
        if not Path(SOCKET).exists():
            return {"running": False}
        time.sleep(0.1)
    return result


def demo():
    """Always use an isolated installed copy and disposable, synthetic project."""
    with tempfile.TemporaryDirectory(prefix="lb-", dir="/tmp") as name:
        base = Path(name).resolve()
        env = {
            "HOME": str(base),
            "LABBATON_HOME": str(base / "state"),
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "PYTHONUTF8": "1",
        }
        # Use a clean interpreter to prevent reusing any imported live configuration.
        result = subprocess.run(
            [sys.executable, "-I", "-m", "labbaton", "_demo"],
            env=env,
            cwd=base,
            capture_output=True,
            text=True,
            timeout=40,
        )
        if result.returncode:
            raise RuntimeError(
                "Demo failed. Install the package in a virtual environment first. "
                + result.stderr[-500:]
            )
        return json.loads(result.stdout)


def simulated_roundtrip():
    if HOME != Path.home() / "state" or HOME.exists():
        raise ValueError("Use labbaton demo")
    initialize()
    root = Path.home() / "sample"
    root.mkdir()
    with (HOME / "demo.log").open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-m", "labbaton", "serve"], stdout=log, stderr=log
        )
        try:
            for _ in range(100):
                if Path(SOCKET).exists():
                    break
                time.sleep(0.05)
            if call("status")["backend"] != "demo":
                raise RuntimeError("Expected demo backend")
            call(
                "project_register",
                dict(
                    project="sample",
                    request_id="sample-reg",
                    root=str(root),
                    goal="Check the review workflow",
                ),
            )
            spec = dict(
                project="sample",
                request_id="sample-job",
                prompt="Review a synthetic comparison",
                effort="high",
                effort_reason="Compare independent inputs",
                acceptance=["Check that this is a simulated report"],
            )
            wid = call("submit_task", spec)["work_id"]
            if call("submit_task", spec)["work_id"] != wid:
                raise RuntimeError("Duplicate job")

            def review(key):
                for _ in range(120):
                    status = call("inspect_work", dict(work_id=key))
                    if (
                        status["state"] == "review"
                        and status.get("model_evidence") == "offline_simulation"
                    ):
                        return status
                    if status["state"] not in ("queued", "running"):
                        break
                    time.sleep(0.1)
                raise RuntimeError("No demo report")

            first = review(wid)
            again = call(
                "decide",
                dict(
                    work_id=wid,
                    verdict="rework",
                    reason="Exercise continuity",
                    prompt="Add a limitation",
                    request_id="sample-fix",
                    effort="xhigh",
                    effort_reason="Check alternatives",
                ),
            )["work_id"]
            final = review(again)
            if first["thread_id"] != final["thread_id"] or first["turn_id"] == final["turn_id"]:
                raise RuntimeError("Unexpected thread or turn ID")
            answer = call(
                "decide", dict(work_id=again, verdict="accept", reason="Synthetic results verified")
            )
            return dict(
                backend="demo",
                state=answer["state"],
                deduplicated=True,
                same_thread=True,
                turns=2,
                remote_calls=0,
            )
        finally:
            try:
                stop()
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(prog="labbaton", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="action", required=True)
    for k, helptext in [
        ("init", "Create a private offline policy without overwriting existing settings"),
        ("demo", "Exercise the installed queue offline in disposable storage"),
        ("serve", "Run the local daemon in the foreground"),
        ("start", "Start a detached daemon"),
        ("stop", "Stop an idle daemon, leaving the ledger intact"),
        ("status", "Check the local queue"),
        ("doctor", "Check local settings without running Codex or SSH"),
        ("mcp", "Serve MCP requests on standard input and output"),
        ("tools", "Print public MCP tool schemas"),
    ]:
        commands.add_parser(k, help=helptext)
    autostart = commands.add_parser("autostart", help="Manage macOS login startup for this user")
    autostart.add_argument("command", choices=["install", "status", "remove"])
    bridge = commands.add_parser("antigravity", help="Manage optional desktop integration")
    bridge.add_argument("command", choices=["install", "status", "remove"])
    bridge.add_argument(
        "--notifications",
        action="store_true",
        help="Also install and enable the notification hook and sidecar",
    )
    request = commands.add_parser(
        "call", help="Call a public tool with a JSON object or - for stdin"
    )
    request.add_argument("tool")
    request.add_argument("arguments", nargs="?", default="{}")
    os.umask(0o077)
    try:
        if sys.argv[1:] == ["_demo"]:
            print_data(simulated_roundtrip())
            return
        args = parser.parse_args()
        k = args.action
        if k != "demo":
            validate_location()
        if k == "init":
            result = {"policy": str(initialize()), "backend": policy()["backend"]}
        elif k == "doctor":
            validate_location()
            from .desktop import load

            cfg = policy()
            profile = load(HOME)
            result = dict(
                backend=cfg["backend"],
                language=profile["language"],
                mcp_server=profile["server_name"],
                model=cfg["model"],
                sqlite=sqlite3.sqlite_version,
                configured_for_ssh=bool(cfg["ssh_host"]),
                codex_on_path=bool(shutil.which(cfg["codex_bin"])),
                ssh_on_path=bool(shutil.which("ssh")),
                state=str(HOME),
            )
        elif k == "demo":
            result = demo()
        elif k == "serve":
            from .director import serve

            serve()
            return
        elif k == "start":
            result = start()
        elif k == "stop":
            result = stop()
        elif k == "mcp":
            from .mcp_bridge import main as stdio

            stdio()
            return
        elif k == "autostart":
            from .autostart import configure

            result = configure(args.command)
        elif k == "antigravity":
            from .antigravity import configure

            if args.notifications and args.command != "install":
                parser.error("--notifications requires install")
            if args.command == "install":
                policy()
            result = configure(args.command, notifications=args.notifications)
        elif k == "status":
            result = call("status")
        else:
            from .api import TOOLS

            if k == "tools":
                result = list(TOOLS.values())
            else:
                if args.tool not in TOOLS:
                    parser.error("Unknown tool. See labbaton tools")
                params = json.loads(sys.stdin.read() if args.arguments == "-" else args.arguments)
                if not isinstance(params, dict):
                    parser.error("Use a JSON object")
                result = call(args.tool, params)
        print_data(result)
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"LabBaton: {error}\n")


if __name__ == "__main__":
    main()

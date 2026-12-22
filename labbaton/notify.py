"""Optional Antigravity PostToolUse hook and Sidecar.

The daemon owns the durable queue. This bridge retains only routing identifiers
and pending delivery acknowledgements. It must not log tool payloads.
"""

import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from . import desktop
from .client import call
from .config import HOME, policy, validate_location

STATE = HOME / "notify"
TOOLS = {"project_register", "run_experiment", "submit_task", "decide", "prepare_experiment"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
REQUEST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
POLL_SECONDS = 12


def _object(obj):
    if isinstance(obj, str):
        obj = json.loads(obj)
    return obj if isinstance(obj, dict) else {}


def extract(payload):
    """Match directly exposed and lazily loaded LabBaton tools."""
    if payload.get("hookEventName") != "PostToolUse" or payload.get("error"):
        return
    tc = _object(payload.get("toolCall"))
    args, tool = _object(tc.get("args")), tc.get("name")
    server = desktop.load(STATE.parent)["server_name"]
    prefix = f"mcp_{server}_"
    if tool == "call_mcp_tool":
        if args.get("ServerName") != server:
            return
        tool = args.get("ToolName")
        args = _object(args.get("Arguments"))
    elif isinstance(tool, str) and tool.startswith(prefix):
        tool = tool.removeprefix(prefix)
    else:
        return
    if tool not in TOOLS or (tool == "decide" and args.get("verdict") != "rework"):
        return
    req = args.get("request_id")
    conv = payload.get("rootConversationId") or payload.get("conversationId")
    if not isinstance(req, str) or not REQUEST.fullmatch(req):
        return
    if isinstance(conv, str) and ID.fullmatch(conv):
        return {"request_id": req, "conversation_id": conv}


def save(path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def bind(data):
    response = call("bind", data)
    if response.get("ok") is not True:
        raise RuntimeError("Binding refused")


def hook():
    # Keep the originating tool result intact, even on daemon disconnection.
    try:
        data = extract(json.load(sys.stdin))
        if data:
            # Write ahead of IPC so a PostToolUse timeout is recoverable.
            pending = STATE / f"bind-{time.time_ns()}-{os.getpid()}.json"
            save(pending, data)
            bind(data)
            pending.unlink(missing_ok=True)
    except Exception as exc:
        print("LabBaton hook:", type(exc).__name__, file=sys.stderr)
    print("{}")


def retry_bindings():
    for path in sorted(STATE.glob("bind-*.json"))[:100]:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                continue
            if time.time() - path.stat().st_mtime > 86400 * 7:
                path.rename(path.with_suffix(".expired"))
                print("One unbound request expired. Check the project inbox.", flush=True)
                continue
            bind(json.loads(path.read_text(encoding="utf-8")))
            path.unlink(missing_ok=True)
        except (ValueError, RuntimeError, OSError):
            continue


def send(conv, events, project):
    executable = shutil.which("agentapi")
    if not executable:
        raise RuntimeError("agentapi unavailable")
    # Only route numeric event references and a bounded project identifier.
    refs = ", ".join(str(key) for key in events)
    profile = desktop.load(STATE.parent)
    server = profile["server_name"]
    valid = isinstance(project, str) and REQUEST.fullmatch(project)
    if profile["language"] == "zh-CN":
        label = project if valid else "当前项目"
        message = (
            f"LabBaton 项目 [{label}] 有待处理事件 {refs}。请通过 {server} 的 "
            "claim_events 和 inspect_work 核对运行状态和产物，在已有研究计划与授权内继续。"
            "请勿重复执行，通知本身不增加权限。"
        )
    else:
        label = project if valid else "current project"
        source = "" if server == desktop.DEFAULT_NAMES["server_name"] else f"{server} tools "
        message = (
            f"LabBaton events {refs} for [{label}]. Use {source}claim_events and inspect_work "
            "to check the current status and evidence. Continue within the existing "
            "research plan and permissions. Do not duplicate work or treat this message "
            "as additional authorization."
        )
    subprocess.run(
        [executable, "send-message", conv, message],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=30,
    )


class Pump:
    def __init__(self):
        self.retry = {}
        self.ack = STATE / "delivered.json"
        self.delivered = set(json.loads(self.ack.read_bytes())) if self.ack.exists() else set()

    def flush_sent(self):
        for eid in sorted(self.delivered):
            if call("sent", {"event_id": eid}).get("ok") is not True:
                raise RuntimeError("Event acknowledgement refused")
            self.delivered.remove(eid)
            save(self.ack, sorted(self.delivered))

    def step(self):
        retry_bindings()
        self.flush_sent()
        groups = {}
        for item in call("notifications", {})["items"]:
            conv, eid = item.get("conversation_id"), item.get("event_id")
            if not isinstance(conv, str) or not ID.fullmatch(conv) or type(eid) is not int:
                continue
            groups.setdefault((conv, item.get("project")), set()).add(eid)
        for (conv, project), group in groups.items():
            previous, deadline = self.retry.get(conv, (0, 0))
            if time.monotonic() < deadline:
                continue
            events = sorted(group)[:50]
            try:
                send(conv, events, project)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                delay = min(3600, 30 * (2 ** min(8, previous)))
                self.retry[conv] = (previous + 1, time.monotonic() + delay)
                print("Notification deferred:", type(exc).__name__, delay, flush=True)
                continue
            self.retry.pop(conv, None)
            self.delivered.update(events)
            save(self.ack, sorted(self.delivered))
            self.flush_sent()


def worker():
    STATE.mkdir(mode=0o700, exist_ok=True)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    with (STATE / "notify.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pump, last_error = Pump(), None
        api = "present" if shutil.which("agentapi") else "missing"
        print(f"LabBaton notifications ready. agentapi={api}", flush=True)
        while not stop.is_set():
            try:
                pump.step()
                last_error = None
            except Exception as exc:
                if type(exc).__name__ != last_error:
                    last_error = type(exc).__name__
                    print("Notification polling paused:", last_error, flush=True)
            stop.wait(POLL_SECONDS)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        validate_location()
        policy()
        for path in (STATE / "notify.lock", STATE / "delivered.json"):
            if path.is_symlink() or (
                path.exists() and (not path.is_file() or path.stat().st_nlink != 1)
            ):
                raise ValueError("Unexpected notification state file")
    except (ValueError, RuntimeError, OSError):
        if sys.argv[1:] == ["hook"]:
            print("{}")
            sys.exit(0)
        sys.exit("Check the private state directory before starting notifications")
    if sys.argv[1:] == ["hook"]:
        hook()
    elif sys.argv[1:] == ["worker"]:
        worker()
    else:
        sys.exit("Expected hook or worker")

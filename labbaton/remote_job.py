"""Small Linux supervisor sent over SSH. All requests arrive on standard input.

The SSH parent reserves a receipt directory before forking. The detached
supervisor records its own identity and waits for the entire foreground job.
A lost transport response never implies that the job did not start.
"""

import fcntl
import hashlib
import json
import os
import re
import signal
import sys
import time
from pathlib import Path
from subprocess import Popen


def identity(pid):
    """Distinguish a live supervisor from a recycled PID, including after boot."""
    proc = Path("/proc") / str(pid)
    try:
        # The comm field can contain both spaces and parentheses.
        rest = (proc / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        if rest[0] in (b"Z", b"X"):
            return None
        return {
            "start": int(rest[19]),
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        }
    except (OSError, ValueError, IndexError):
        return None


def write_state(directory, state):
    scratch = directory / "next.json"
    with scratch.open("w", encoding="utf-8") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    scratch.replace(directory / "state.json")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt(directory, fingerprint=None):
    info = {"job_id": directory.name, "log": str(directory / "output.log")}
    statefile = directory / "state.json"
    try:
        state = json.loads(statefile.read_bytes())
    except FileNotFoundError:
        return dict(info, state="missing")
    if fingerprint is not None and fingerprint != state["fingerprint"]:
        return dict(
            info, state="conflict", detail="Job ID already reserved for another invocation."
        )
    if state["state"] in ("starting", "running"):
        if "pid" in state and identity(state["pid"]) != state["identity"]:
            # Allow for exit between the original read and the process check.
            state = json.loads(statefile.read_bytes())
            if state["state"] in ("starting", "running"):
                return dict(
                    info, state="unknown", detail="Supervisor lost without a recorded exit."
                )
        elif "pid" not in state and time.time() - state["created"] > 15:
            return dict(info, state="unknown", detail="Reservation has no confirmed supervisor.")
    for key in ("state", "pid", "exit_code", "signal", "detail"):
        if key in state:
            info[key] = state[key]
    return info


def supervise(directory, state, cwd, argv):
    child = None
    try:
        os.setsid()
        with open(os.devnull, "rb") as source, (directory / "output.log").open("ab") as log:
            os.dup2(source.fileno(), 0)
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
        # Release the launch lock and every inherited SSH descriptor.
        for name in os.listdir("/proc/self/fd"):
            if int(name) > 2:
                try:
                    os.close(int(name))
                except OSError:
                    pass
        pid = os.getpid()
        token = identity(pid)
        if token is None:
            raise OSError("Cannot establish process identity")
        state.update(pid=pid, identity=token)
        write_state(directory, state)
        child = Popen(argv, cwd=cwd)
        state["state"] = "running"
        write_state(directory, state)
        rc = child.wait()
        if rc < 0:
            state["signal"] = -rc
            rc = 128 - rc
        state.update(state="failed" if rc else "succeeded", exit_code=rc)
        write_state(directory, state)
    except (OSError, ValueError, RuntimeError) as exc:
        # A supervision failure after launch cannot establish the child outcome.
        state.update(state="unknown" if child else "launch_error", detail=str(exc))
        write_state(directory, state)
    finally:
        os._exit(0)


def handle(req):
    if sys.platform != "linux" or not Path("/proc/self/stat").is_file():
        raise OSError("LabBaton remote jobs require Linux with /proc")
    job = req["job_id"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", job):
        raise ValueError("Invalid job ID")
    directory = Path.home() / ".local/state/labbaton/jobs" / job
    if directory.resolve() != directory:
        raise ValueError("Job directory cannot traverse symlinks")
    if req["op"] == "status":
        return receipt(directory)
    if req["op"] != "start":
        raise ValueError("Unknown job method")
    cwd, argv = Path(req["cwd"]), req["argv"]
    if cwd.resolve() != cwd or not cwd.is_dir() or cwd.name != job:
        raise ValueError("Expected the staged job directory")
    if not Path(argv[0]).is_absolute() or argv[1:] != ["-I", "-u", "lb-run.py"]:
        raise ValueError("Expected the isolated foreground runner")
    fingerprint = hashlib.sha256(json.dumps([str(cwd), argv]).encode()).hexdigest()
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (directory / "launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        known = receipt(directory, fingerprint)
        if known["state"] != "missing":
            return known
        state = {"fingerprint": fingerprint, "state": "starting", "created": time.time()}
        write_state(directory, state)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            pid = os.fork()
        except OSError as exc:
            state.update(state="launch_error", detail=str(exc))
            write_state(directory, state)
        else:
            if pid == 0:
                supervise(directory, state, cwd, argv)
    # The first response usually includes the supervisor PID.
    for _ in range(20):
        result = receipt(directory, fingerprint)
        if result["state"] != "starting":
            return result
        time.sleep(0.05)
    return receipt(directory, fingerprint)


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(handle(json.load(sys.stdin))))

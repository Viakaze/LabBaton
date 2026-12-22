"""Staged, isolated Python wrapper for an approved foreground experiment."""

import hashlib
import importlib.metadata
import json
import os
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path


def write(name, obj):
    tmp = Path(name + ".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(name)


def live_group(group):
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_bytes().rsplit(b") ", 1)[1].split()
            if int(fields[2]) == group and fields[0] not in (b"Z", b"X"):
                return True
        except (OSError, ValueError, IndexError):
            continue
    return False


def stop_group(group):
    for sig, wait in [(signal.SIGTERM, 15), (signal.SIGKILL, 5)]:
        try:
            os.killpg(group, sig)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + wait
        while live_group(group) and time.monotonic() < deadline:
            time.sleep(0.25)
        if not live_group(group):
            break
    if live_group(group):
        raise RuntimeError("Could not confirm process group shutdown")


def main():
    config = json.loads(Path("lb-manifest.json").read_bytes())
    if Path.cwd() != Path(config["remote_dir"]):
        raise ValueError("Unexpected job directory")
    if config["entry"] not in config["inputs"]:
        raise ValueError("Entry script absent from frozen inputs")
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != config["wrapper"]:
        raise ValueError("Unexpected runner version")
    for name, digest in config["inputs"].items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest:
            raise ValueError("Input changed: " + name)
    stop = Path(".labbaton-stop")
    if stop.exists():
        return 130
    index = str(config["gpu_index"])
    os.environ["CUDA_VISIBLE_DEVICES"] = index
    os.environ["PYTHONUNBUFFERED"] = "1"
    memory = subprocess.check_output(
        ["nvidia-smi", "-i", index, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
        text=True,
        timeout=10,
    )
    if int(memory.strip()) < config["min_free_mib"]:
        raise RuntimeError("Insufficient GPU memory at launch")
    gpu = subprocess.check_output(
        [
            "nvidia-smi",
            "-i",
            index,
            "--query-gpu=name,driver_version,memory.free,utilization.gpu",
            "--format=csv",
        ],
        text=True,
        timeout=10,
    ).strip()
    packages = sorted(
        f"{d.metadata.get('Name')}=={d.version}" for d in importlib.metadata.distributions()
    )
    write(
        "lb-env.json",
        {
            "python": sys.executable,
            "version": sys.version,
            "platform": platform.platform(),
            "cwd": os.getcwd(),
            "started": time.time(),
            "manifest": config,
            "gpu": gpu,
            "packages": packages,
        },
    )
    if stop.exists():
        return 130
    # The runner is isolated (-I). The reviewed script can import its own sibling modules.
    child = subprocess.Popen(
        [sys.executable, "-u", "--", config["entry"], *config["args"]],
        start_new_session=True,
    )
    cancelled = False
    while child.poll() is None:
        if stop.exists():
            cancelled = True
            stop_group(child.pid)
            break
        time.sleep(0.35)
    rc = child.wait()
    if live_group(child.pid):
        stop_group(child.pid)
        rc = 67
    if cancelled:
        rc = 130
    missing = [f for f in config["outputs"] if not Path(f).is_file() or not Path(f).stat().st_size]
    if missing and rc == 0:
        rc = 66
    write(
        "lb-exit.json",
        {"finished": time.time(), "returncode": rc, "cancelled": cancelled, "missing": missing},
    )
    return rc if rc >= 0 else 128 - rc


if __name__ == "__main__":
    sys.exit(main())

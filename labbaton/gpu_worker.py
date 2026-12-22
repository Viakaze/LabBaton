"""SSH transport for Linux GPU jobs.

Each job has a unique directory. A missing transport response requires a
receipt query on the same host before an idempotent retry can be considered.
Only a local policy can name the SSH alias and Python executable.
"""

import hashlib
import inspect
import json
import os
import re
import shlex
import signal
import subprocess
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PurePosixPath

from .config import policy

MAX_STAGE = 32 * 1024 * 1024
MAX_FILES = 256 + 2  # frozen inputs, lb-run.py and lb-manifest.json
MAX_FETCH = 64 * 1024 * 1024
STATES = {
    "missing",
    "conflict",
    "starting",
    "running",
    "succeeded",
    "failed",
    "launch_error",
    "unknown",
}
_TARGET = ContextVar("ssh_settings", default=None)


class GPUError(RuntimeError):
    """No authoritative response. Do not infer completion."""


def _job(job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", job_id):
        raise ValueError("Invalid LabBaton job ID")
    return job_id


def _path(name, absolute=False):
    if (
        not isinstance(name, str)
        or not name
        or name.startswith("/") != absolute
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
        or len(name.encode()) > 4096
    ):
        raise ValueError("Expected a clean " + ("absolute" if absolute else "relative") + " path")
    for item in name[int(absolute) :].lower().split("/"):
        if (
            item
            in (
                "",
                ".",
                "..",
                ".ssh",
                ".gnupg",
                ".aws",
                ".netrc",
                ".git",
                ".codex",
                ".gemini",
                ".labbaton-stop",
                ".env",
                "auth.json",
                "id_rsa",
                "id_ed25519",
                "id_ecdsa",
                "id_dsa",
            )
            or item.startswith(".env.")
            or item.endswith((".pem", ".key", ".p12", ".pfx"))
        ):
            raise ValueError("Traversal, control or credential path rejected")
    return name


def _local(name):
    name = _path(os.fspath(name), True)
    if sys.platform == "darwin" and name.startswith(("/var/", "/tmp/")):
        name = "/private" + name
    return name


def _settings():
    pinned = _TARGET.get()
    if pinned is not None:
        return pinned
    cfg = policy()
    host = cfg.get("ssh_host")
    if (
        not host
        or not isinstance(host, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}", host)
    ):
        raise ValueError("Set ssh_host to a trusted SSH config alias before using remote compute")
    return {
        "host": host,
        "base": _path(cfg.get("remote_base"), True),
        "python": _path(cfg.get("remote_python"), True),
    }


@contextmanager
def target(ssh_host):
    """Pin this worker's transport while upload, launch and receipt checks run."""
    cfg = _settings()
    if cfg["host"] != ssh_host:
        raise ValueError("The configured SSH alias no longer matches the job manifest")
    token = _TARGET.set(cfg)
    try:
        yield
    finally:
        _TARGET.reset(token)


def _directory(name, job_id=None):
    raw = _path(name, True)
    path = PurePosixPath(raw)
    if PurePosixPath(_settings()["base"]) not in path.parents:
        raise ValueError("Work directory outside remote_base")
    if job_id is not None and path.name != _job(job_id):
        raise ValueError("Job directory does not match job ID")
    return raw


def _call(cmd, payload, timeout):
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        try:
            out, err = proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise GPUError("SSH timed out. Check the original job ID before retrying.") from exc
    if proc.returncode:
        # Never return a full traceback, server login banner or raw echoed script.
        lines = err.decode("utf-8", "replace").strip().splitlines()
        detail = lines[-1][:400] if lines else "no diagnostic"
        raise GPUError(f"SSH request failed ({proc.returncode}): {detail}")
    try:
        answer = json.loads(out)
    except ValueError as exc:
        raise GPUError("Invalid SSH response") from exc
    if not isinstance(answer, dict):
        raise GPUError("Invalid SSH response")
    return answer


def _remote(req):
    # Only the constant, packaged helper code enters the remote shell. All data,
    # including arguments, paths and filenames, are transported via JSON stdin.
    host = _settings()["host"]
    if req["op"] in ("start", "status"):
        code = Path(__file__).with_name("remote_job.py").read_text(encoding="utf-8")
    else:
        code = (
            "import json,sys\n"
            + inspect.getsource(_host_op)
            + "\nprint(json.dumps(_host_op(json.load(sys.stdin))))\n"
        )
    command = shlex.join(["python3", "-I", "-B", "-c", code])
    cmd = [
        "ssh",
        "-T",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=2",
        host,
        command,
    ]
    return _call(
        cmd,
        json.dumps(req, ensure_ascii=True).encode("ascii"),
        timeout=300 if req["op"] in ("read", "write") else 45,
    )


def _receipt(action, job_id, **args):
    out = _remote(dict(op=action, job_id=_job(job_id), **args))
    state = out.get("state")
    pid, code = out.get("pid"), out.get("exit_code")
    if (
        out.get("job_id") != job_id
        or state not in STATES
        or (state in ("running", "succeeded", "failed") and (type(pid) is not int or pid <= 0))
        or (
            state in ("succeeded", "failed")
            and (type(code) is not int or code < 0 or (code == 0) != (state == "succeeded"))
        )
    ):
        raise GPUError("Inconsistent remote receipt for " + job_id)
    return out


def start(job_id: str, spec: dict) -> dict:
    cwd = _directory(spec["remote_dir"], job_id)
    argv = spec["argv"]
    if argv != [_settings()["python"], "-I", "-u", "lb-run.py"]:
        raise ValueError("Expected the configured isolated Python runner")
    return _receipt("start", job_id, cwd=cwd, argv=argv)


def status(job_id: str) -> dict:
    return _receipt("status", job_id)


def _host_op(req):
    """Shared local and remote file I/O with size, checksum and symlink checks."""
    import base64
    import csv
    import hashlib
    import os
    import platform
    import secrets
    import shutil
    import stat
    import subprocess
    import sys
    from contextlib import contextmanager

    op, home = req["op"], os.path.expanduser("~")
    if op == "probe":
        if sys.platform != "linux" or not os.path.isfile("/proc/self/stat"):
            raise OSError("LabBaton expects Linux with /proc")
        exe = req["python"]
        if not os.path.isfile(exe) or not os.access(exe, os.X_OK):
            raise OSError("The configured remote_python is absent or not executable")
        base = req["base"]
        while not os.path.exists(base):
            base = os.path.dirname(base)
        if not os.path.isdir(base) or base != os.path.realpath(base):
            raise OSError("remote_base must be a directory without symlink components")
        raw = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            timeout=12,
            text=True,
        )
        gpus = []
        for index, name, total, free, util in csv.reader(raw.splitlines(), skipinitialspace=True):
            gpus.append(
                {
                    "index": int(index),
                    "name": name,
                    "total_mib": int(total),
                    "free_mib": int(free),
                    "utilization_pct": int(util) if util.isdigit() else None,
                }
            )
        return {
            "host": req["host"],
            "python": platform.python_version(),
            "gpus": gpus,
            "default_python": exe,
            "free_disk_bytes": shutil.disk_usage(base).free,
        }

    root = req.get("root")
    if op == "logs":
        root = home + "/.local/state/labbaton/jobs/" + req["job_id"]

    @contextmanager
    def parent(name, create=False):
        # Walk with openat and O_NOFOLLOW; never traverse links, even on a rename race.
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            parts = (root[1:] + "/" + name).split("/")
            if not root.startswith("/") or any(p in ("", ".", "..") for p in parts):
                raise ValueError("Unsafe path component")
            for part in parts[:-1]:
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd, parts[-1]
        finally:
            os.close(fd)

    def read_at(fd, leaf, limit, tail=False):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(leaf, flags, dir_fd=fd), "rb") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                raise ValueError("Expected regular file with one link")
            if tail:
                stream.seek(max(0, meta.st_size - limit))
            elif meta.st_size > limit:
                raise ValueError("File exceeds transfer limit or conflicts with expected size")
            data = stream.read(limit + 1)
            if not tail and len(data) > limit:
                raise ValueError("File grew beyond transfer limit")
            return data, bool(meta.st_mode & 0o100)

    if op == "logs":
        with parent("output.log") as (fd, leaf):
            data, _ = read_at(fd, leaf, 128 * 1024, tail=True)
        return {"text": "\n".join(data.decode("utf-8", "replace").splitlines()[-req["lines"] :])}
    if op == "read":
        with parent(req["name"]) as (fd, leaf):
            data, executable = read_at(fd, leaf, req["limit"])
        return {
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "executable": executable,
            "content": base64.b64encode(data).decode("ascii"),
        }

    def same(fd, leaf, info):
        data, _ = read_at(fd, leaf, info["bytes"])
        if hashlib.sha256(data).hexdigest() != info["sha256"]:
            raise FileExistsError("Refusing to overwrite conflicting file: " + leaf)

    if op == "check":
        missing = []
        for name, info in req["files"].items():
            try:
                with parent(name) as (fd, leaf):
                    same(fd, leaf, info)
            except FileNotFoundError:
                missing.append(name)
        return {"missing": missing}
    if op not in ("write", "stop"):
        raise ValueError("Unknown IO operation")
    uploaded = []
    for name, info in req["files"].items():
        data = base64.b64decode(info["content"], validate=True)
        if len(data) != info["bytes"] or hashlib.sha256(data).hexdigest() != info["sha256"]:
            raise ValueError("Transfer checksum mismatch")
        with parent(name, create=op != "stop") as (fd, leaf):
            temp = ".lb-" + secrets.token_hex(12)
            handle = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o700 if info.get("executable") else 0o600,
                dir_fd=fd,
            )
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temp, leaf, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    uploaded.append(name)
                except FileExistsError:
                    same(fd, leaf, info)
            finally:
                os.unlink(temp, dir_fd=fd)
    return {"uploaded": uploaded}


def probe() -> dict:
    return _remote(dict(op="probe", **_settings()))


def logs(job_id: str, lines: int = 60) -> str:
    if type(lines) is not int or not 1 <= lines <= 1000:
        raise ValueError("lines must be 1..1000")
    return _remote({"op": "logs", "job_id": _job(job_id), "lines": lines})["text"]


def stage(local_dir: str, files: list, remote_dir: str) -> dict:
    """Only explicitly named missing inputs. No recursion, overwrites or link traversal."""
    src, dst = _local(local_dir), _directory(remote_dir)
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError("Expected 1..258 explicit relative file paths")
    data, remaining = {}, MAX_STAGE
    for name in files:
        name = _path(name)
        if name in data:
            raise ValueError("Duplicate input path")
        item = _host_op({"op": "read", "root": src, "name": name, "limit": remaining})
        remaining -= item["bytes"]
        data[name] = item
    manifest = {n: {k: v for k, v in info.items() if k != "content"} for n, info in data.items()}
    missing = _remote({"op": "check", "root": dst, "files": manifest})["missing"]
    uploaded = []
    if missing:
        payload = {n: data[n] for n in missing}
        uploaded = _remote({"op": "write", "root": dst, "files": payload})["uploaded"]
    return {
        "remote_dir": dst,
        "uploaded": uploaded,
        "unchanged": [n for n in files if n not in uploaded],
        "bytes": sum(data[n]["bytes"] for n in uploaded),
        "sha256": {n: info["sha256"] for n, info in data.items()},
    }


def fetch(job_id: str, remote_dir: str, relative: str, dest_dir: str) -> dict:
    """Retrieve a bounded artifact. Never install a fetched result as executable."""
    _job(job_id)
    src, name, dst = _directory(remote_dir, job_id), _path(relative), _local(dest_dir)
    item = _remote({"op": "read", "root": src, "name": name, "limit": MAX_FETCH})
    if not 0 <= item["bytes"] <= MAX_FETCH or len(item["content"]) > (MAX_FETCH + 2) // 3 * 4:
        raise GPUError("Invalid transfer size")
    item["executable"] = False
    _host_op({"op": "write", "root": dst, "files": {name: item}})
    return {
        "job_id": job_id,
        "path": os.path.join(os.fspath(dest_dir), name),
        "sha256": item["sha256"],
        "bytes": item["bytes"],
    }


def cooperative_stop(remote_dir: str) -> dict:
    """Request cancellation of the wrapper, never claim that it already stopped."""
    dst = _directory(remote_dir)
    marker = {"content": "", "bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()}
    out = _remote({"op": "stop", "root": dst, "files": {".labbaton-stop": marker}})
    return {"remote_dir": dst, "requested": True, "created": bool(out["uploaded"])}

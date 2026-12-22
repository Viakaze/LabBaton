"""LabBaton. One local writer, short transactions, detached GPU receipts."""

import fcntl
import hashlib
import html
import json
import os
import re
import shutil
import socketserver
import sqlite3
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import codex_worker as cx
from . import gpu_worker as gpu
from .api import TOOLS
from .config import HOME, SOCKET, policy, validate_location
from .desktop import load as desktop_profile
from .localization import dashboard_text

BASE = Path(__file__).resolve().parent
mutex = threading.RLock()
stops = {}
active = set()
dashboard_language = "en"


def stamp():
    return int(time.time())


def dump(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True)


def sha(x):
    return hashlib.sha256(x).hexdigest()


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def atomic(path, data):
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex)
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode())
    tmp.replace(path)


def identifier(v):
    require(
        isinstance(v, str) and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}", v),
        "Invalid project or request identifier",
    )
    return v


def safe_file(v):
    require(
        isinstance(v, str)
        and v
        and not v.startswith("/")
        and len(v) < 512
        and not any(ord(c) < 32 for c in v),
        "Expected relative file",
    )
    for bit in v.split("/"):
        require(
            bit
            and bit[0] != "."
            and bit.lower()
            not in (
                "id_rsa",
                "id_ed25519",
                "id_dsa",
                "id_ecdsa",
                "credentials.json",
                "auth.json",
                "secrets.json",
                "node_modules",
            )
            and not bit.lower().endswith((".pem", ".key", ".p12", ".pfx", ".env")),
            "Hidden/secret or invalid input: " + v,
        )
    return v


def snapshot(root, files, dest):
    require(len(files) <= 256 and len(set(files)) == len(files), "At most 256 distinct files")
    digests = {}
    size = 0
    dest.mkdir(parents=True, exist_ok=True)
    for name in files:
        f = root / safe_file(name)
        require(
            f.resolve() == f and f.is_file() and not f.is_symlink() and f.stat().st_nlink == 1,
            "Missing file, hardlink or symlink: " + name,
        )
        size += f.stat().st_size
        require(
            size <= 30 * 1024**2,
            "Snapshot over 30 MiB; use data already on gpu or list only needed files",
        )
        data = f.read_bytes()
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic(target, data)
        digests[name] = sha(data)
    return digests


def validate(method, a):
    schema = TOOLS[method]["inputSchema"]
    require(isinstance(a, dict) and set(a) <= set(schema["properties"]), "Unsupported argument")
    for key in schema["required"]:
        require(key in a, "Missing " + key)
    for key, value in a.items():
        spec = schema["properties"][key]
        if spec["type"] == "string":
            require(isinstance(value, str) and value.strip(), "Empty " + key)
        if spec["type"] == "array":
            require(
                isinstance(value, list) and all(isinstance(s, str) and s.strip() for s in value),
                "Invalid " + key,
            )
        if spec["type"] == "integer":
            require(type(value) is int, "Invalid " + key)
        if "enum" in spec:
            require(value in spec["enum"], "Invalid " + key)
    for k in ("project", "request_id", "work_id", "source_work_id"):
        if k in a:
            identifier(a[k])


def init():
    global db, dashboard_language
    dashboard_language = desktop_profile(HOME)["language"]
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if HOME.stat().st_mode & 0o077:
        raise ValueError("Use a private state directory with mode 0700")
    db = sqlite3.connect(HOME / "ledger.db", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript("""PRAGMA journal_mode=WAL;
    PRAGMA synchronous=FULL;
    CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,root TEXT,goal TEXT,paused INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS work(id TEXT PRIMARY KEY,project TEXT,kind TEXT,state TEXT,updated INT,body TEXT);
    CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,hash TEXT,project TEXT,work TEXT,response TEXT);
    CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY,project TEXT,created INT,body TEXT);
    CREATE TABLE IF NOT EXISTS binding(request TEXT PRIMARY KEY,conversation TEXT);
    CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,project TEXT,work TEXT,created INT,state TEXT,claimed INT DEFAULT 0,sent INT DEFAULT 0,closed INT DEFAULT 0);
    """)
    with db:
        query("create index if not exists by_state on work(state)")
        for w in works():
            if w.get("legacy_remote"):
                require(
                    w["state"] in ("review", "accepted", "rejected", "failed", "cancelled"),
                    "Unresolved archived job. Finish it in the source installation first.",
                )
            if w["kind"] == "codex" and w["state"] in ("running", "cancelling"):
                w["error"] = (
                    "Interrupted during execution. Check the workspace and thread before retrying."
                )
                save(w, "uncertain")
        dashboard()


@contextmanager
def tx():
    with mutex, db:
        yield


def query(sql, *p):
    return db.execute(sql, p)


def one(sql, *p):
    r = query(sql, *p).fetchone()
    require(r is not None, "Record not found")
    return dict(r)


def project(name):
    return one("select * from projects where id=?", name)


def work(wid):
    return json.loads(one("select body from work where id=?", wid)["body"])


def works(name=None):
    rows = query(
        "select body from work " + ("where project=? " if name else "") + "order by rowid desc",
        *([name] if name else []),
    )
    return [json.loads(r[0]) for r in rows]


def folder(w):
    return HOME / "runs" / w["project"] / w["id"]


def summary(w):
    return {
        k: w[k]
        for k in [
            "id",
            "project",
            "kind",
            "state",
            "updated",
            "goal",
            "role",
            "model",
            "effort",
            "receipt",
            "error",
            "wait",
            "parent",
            "digest",
            "thread_id",
            "verdict",
        ]
        if k in w
    }


def save(w, state=None):
    changed = w.get("state") != state and state is not None
    if state:
        w["state"] = state
    w["updated"] = stamp()
    query(
        "insert into work values(?,?,?,?,?,?) on conflict(id) do update set state=excluded.state,updated=excluded.updated,body=excluded.body",
        w["id"],
        w["project"],
        w["kind"],
        w["state"],
        w["updated"],
        dump(w),
    )
    if changed:
        if state in ("review", "failed", "uncertain", "blocked") or (
            w["kind"] == "gpu" and state == "running"
        ):
            query(
                "insert into events(project,work,created,state) values(?,?,?,?)",
                w["project"],
                w["id"],
                stamp(),
                state,
            )
        if state in (
            "accepted",
            "rejected",
            "superseded",
            "cancelled",
            "review",
            "failed",
            "submitted",
        ):
            query("update events set closed=1 where work=? and state!=?", w["id"], state)
        dashboard()
    atomic(folder(w) / "record.json", json.dumps(w, indent=2, ensure_ascii=False))


def dashboard():
    template = Path(__file__).with_name("dashboard.html").read_text()
    template, states = dashboard_text(template, dashboard_language)
    rows = []
    for r in query("select body from work order by updated desc,rowid desc limit 250"):
        w = json.loads(r[0])
        rec = w.get("receipt", {})
        state = w["state"]
        row = [
            w["project"],
            w["id"],
            states.get(state, state),
            w.get("goal", "")[:140],
            w.get("effort", "SSH worker"),
            rec.get("pid", w.get("confirmed_pid", "—")),
            time.strftime("%m-%d %H:%M", time.localtime(w["updated"])),
        ]
        cells = [html.escape(str(i)) for i in row]
        cells[1] = (
            '<a href="'
            + html.escape((folder(w) / "record.json").as_uri())
            + '">'
            + cells[1]
            + "</a>"
        )
        rows.append(
            '<tr data-state="'
            + html.escape(state)
            + '">'
            + "".join("<td>" + s + "</td>" for s in cells)
            + "</tr>"
        )
    atomic(
        HOME / "index.html",
        template.replace("{{TIME}}", time.strftime("%Y-%m-%d %H:%M:%S")).replace(
            "{{ROWS}}", "".join(rows)
        ),
    )


def validate_effort(a, p):
    require(a.get("effort_reason", "").strip(), "The lead agent must supply effort_reason")
    allowed = ["low", "medium", "high", "xhigh", "max"]

    require(a.get("effort") in allowed, "Explicit enabled reasoning effort required")


def create(a, kind, parent=None):
    proj = project(a["project"])
    dep = parent["depends_on"] if parent else a.get("depends_on", [])
    for d in dep:
        require(work(d)["project"] == proj["id"], "Cross-project dependency")
    wid = ("lb-g-" if kind == "gpu" else "lb-c-") + uuid.uuid4().hex[:16]
    w = dict(
        id=wid,
        kind=kind,
        project=proj["id"],
        request_id=a["request_id"],
        depends_on=dep,
        created=stamp(),
    )
    out = folder(w)
    out.mkdir(parents=True)
    w["artifacts"] = str(out)
    root = Path(proj["root"])
    p = policy()
    if kind == "codex":
        validate_effort(a, p)
        w["backend"] = p["backend"]
        require(a["acceptance"], "Acceptance criteria required")
        w.update(
            goal=a["prompt"][:200],
            prompt=a["prompt"],
            acceptance=a["acceptance"],
            effort=a["effort"],
            effort_reason=a["effort_reason"],
            sandbox=a.get("sandbox", "read-only"),
            role=a.get("role", "research"),
            files=a.get("files", []),
        )
        if parent:
            if parent["sandbox"] == "workspace-write":
                # Preserve the reviewed attempt before resuming the same thread.
                frozen = folder(parent) / "pre-rework"
                if not frozen.exists():
                    tmp = folder(parent) / ("freeze-" + uuid.uuid4().hex)
                    shutil.copytree(parent["cwd"], tmp, symlinks=True)
                    tmp.rename(frozen)
                parent["frozen_workspace"] = str(frozen)
            w.update(parent=parent["id"], cwd=parent["cwd"], inputs=parent.get("inputs", {}))
            if parent.get("thread_id") and parent.get("model") == p["model"]:
                w.update(thread_id=parent["thread_id"])
        elif w["sandbox"] == "workspace-write":
            w["cwd"] = str(out / "workspace")
            w["inputs"] = snapshot(root, w["files"], Path(w["cwd"]))
        else:
            w["cwd"] = str(root)
        save(w, "queued")
    else:
        require(p["ssh_host"], "Remote execution disabled. Configure a trusted SSH alias first.")
        if a.get("source_work_id"):
            src = work(a["source_work_id"])
            require(
                src["project"] == proj["id"]
                and src["kind"] == "codex"
                and src["sandbox"] == "workspace-write"
                and src["state"] == "accepted",
                "Source must be accepted workspace",
            )
            root = Path(src["cwd"])
            w["source_work_id"] = src["id"]
        require(
            a["entry"].endswith(".py") and a["entry"] in a["files"],
            "Provide a Python entry in files",
        )
        require(
            len(a["outputs"]) == len(set(a["outputs"])) and 0 < len(a["outputs"]) <= 16,
            "Declare 1–16 result files",
        )
        for f in a["outputs"] + a["files"]:
            require(not safe_file(f).startswith("lb-"), "Reserved filename")
        require(not set(a["outputs"]) & set(a["files"]), "Output cannot replace input")
        inp = out / "inputs"
        dig = snapshot(root, a["files"], inp)
        minimum = max(a.get("min_free_mib", 0), p["min_free_mib"])
        manifest = dict(
            ssh_host=p["ssh_host"],
            inputs=dig,
            entry=a["entry"],
            args=a.get("args", []),
            outputs=a["outputs"],
            gpu_index=p["gpu_index"],
            min_free_mib=minimum,
            python=p["remote_python"],
            remote_dir=p["remote_base"] + "/" + proj["id"] + "/" + wid,
            wrapper=sha((BASE / "remote_run.py").read_bytes()),
        )
        atomic(inp / "lb-run.py", (BASE / "remote_run.py").read_bytes())
        atomic(inp / "lb-manifest.json", dump(manifest))
        w.update(
            manifest=manifest,
            digest=sha(dump(manifest).encode()),
            goal=a["goal"],
            remote_dir=manifest["remote_dir"],
        )
        save(w, "prepared")
    return w


def response(w):
    return dict(
        summary(w),
        work_id=w["id"],
        artifacts=w["artifacts"],
        **({"manifest": w["manifest"]} if w["kind"] == "gpu" else {}),
    )


def mutate(m, a):
    name = a.get("project")
    if m == "project_register":
        root = Path(a["root"])
        require(root.is_absolute() and root.is_dir(), "Project directory required")
        root = root.resolve()
        user_home = Path.home().resolve()
        state = HOME.resolve()
        require(
            root != user_home
            and user_home in root.parents
            and not any(part.startswith(".") for part in root.relative_to(user_home).parts)
            and root != state
            and state not in root.parents
            and root not in state.parents,
            "Choose a specific project under your home",
        )
        query(
            "insert or ignore into projects(id,root,goal) values(?,?,?)", name, str(root), a["goal"]
        )
        proj = project(name)
        require(
            proj["root"] == str(root) and proj["goal"] == a["goal"],
            "Project already registered differently",
        )
        return proj
    if m in ("submit_task", "prepare_experiment"):
        return response(create(a, "codex" if m == "submit_task" else "gpu"))
    if m == "record_decision":
        project(name)
        require(a["evidence"], "Missing evidence")
        n = query(
            "insert into decisions(project,created,body) values(?,?,?)", name, stamp(), dump(a)
        ).lastrowid
        path = HOME / "runs" / name / "decisions"
        path.mkdir(parents=True, exist_ok=True)
        atomic(path / ("D%05d.json" % n), json.dumps(a, ensure_ascii=False, indent=2))
        return dict(decision_id=n)
    if m == "control" and a["action"] in ("pause", "resume"):
        project(name)
        query("update projects set paused=? where id=?", int(a["action"] == "pause"), name)
        return project(name)
    w = work(a["work_id"])
    if w.get("legacy_remote") and m in ("run_experiment", "control"):
        raise ValueError("An archived job cannot be submitted, cancelled or reconciled")
    if m == "run_experiment":
        require(
            w["kind"] == "gpu" and policy()["ssh_host"] == w["manifest"]["ssh_host"],
            "Worker settings changed. Prepare a new job.",
        )
        require(
            w["state"] == "prepared" and w["digest"] == a["digest"],
            "Expected prepared manifest and exact digest",
        )
        w.update(review=a["review"], request_id=a["request_id"])
        save(w, "queued")
    elif m == "control":
        require(w["project"] == name, "Project mismatch")
        if a["action"] == "reconcile":
            require(
                w["kind"] == "gpu"
                and w["state"] in ("uncertain", "blocked", "running", "submitted", "fetching")
                and w["id"] not in active,
                "Check state and retry after current check",
            )
            require(
                w.get("sent_at") and w.get("receipt", {}).get("state") != "conflict",
                "Reconcile only an already submitted non-conflicting job",
            )
            w.pop("error", None)
            w["next"] = 0
            w["status_only"] = True
            save(w, "submitted")
        else:
            require(
                w["state"] in ("prepared", "queued", "submitted", "running", "blocked", "staging"),
                "Not cancellable",
            )
            w["next"] = 0
            if w["id"] in stops:
                stops[w["id"]].set()
            save(
                w,
                "cancelling" if w["state"] in ("running", "submitted", "staging") else "cancelled",
            )
    elif m == "decide":
        require(w["state"] in ("review", "failed", "uncertain", "blocked"), "Not awaiting decision")
        if a["verdict"] == "accept":
            require(w["state"] == "review", "Cannot accept unverified execution")
        w.update(reason=a["reason"], verdict=a["verdict"])
        if a["verdict"] == "rework":
            require(
                w["kind"] == "codex" and w["state"] in ("failed", "review"),
                "New GPU manifest or manual reconciliation required",
            )
            require(
                all(a.get(k) for k in ("request_id", "prompt", "effort", "effort_reason")),
                "Rework needs request_id, prompt, effort, effort_reason",
            )
            new = create(
                dict(
                    a,
                    project=w["project"],
                    role=w["role"],
                    sandbox=w["sandbox"],
                    files=w["files"],
                    acceptance=w["acceptance"],
                ),
                "codex",
                w,
            )
            w["successor"] = new["id"]
            save(w, "superseded")
            return response(new)
        save(w, "accepted" if a["verdict"] == "accept" else "rejected")
    else:
        raise ValueError(m)
    return response(w)


def dispatch(m, a):
    if m in TOOLS:
        validate(m, a)
    elif m not in ("bind", "notifications", "sent"):
        raise ValueError("Unknown method")
    if m == "gpu_probe":
        return gpu.probe()
    if m == "capabilities":
        return cx.capabilities(policy())
    if m == "inspect_work":
        with tx():
            w = work(a["work_id"])
        if w["kind"] == "gpu" and a.get("tail", 0) > 0 and w.get("sent_at"):
            limit = min(500, a["tail"])
            if w.get("legacy_remote"):
                # Archived job IDs are outside this worker's receipt namespace.
                log = folder(w) / "output.log"
                if log.is_file() and not log.is_symlink():
                    w["log_tail"] = "\n".join(log.read_text(errors="replace").splitlines()[-limit:])
                    w["log_source"] = "archive"
                else:
                    w["log_source"] = "unavailable"
            else:
                with gpu.target(w["manifest"]["ssh_host"]):
                    w["log_tail"] = gpu.logs(w["id"], limit)
        if w["kind"] == "codex" and (folder(w) / "report.md").exists():
            w["report"] = (folder(w) / "report.md").read_text()[:60000]
        return w
    with tx():
        if m == "status":
            return dict(
                pid=os.getpid(),
                model=policy()["model"],
                dashboard=str(HOME / "index.html"),
                backend=policy()["backend"],
                gpu_enabled=bool(policy()["ssh_host"]),
                projects=[r[0] for r in query("select id from projects")],
                counts=dict(query("select state,count(*) from work group by state")),
            )
        if m == "bind":
            key = identifier(a["request_id"])
            require(
                re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", a["conversation_id"]),
                "Invalid conversation",
            )
            if query("select id from requests where id=?", key).fetchone():
                query("insert or ignore into binding values(?,?)", key, a["conversation_id"])
            return {"ok": True}
        if m == "notifications":
            return {
                "items": [
                    dict(r)
                    for r in query("""select e.id event_id,e.project,e.work work_id,b.conversation conversation_id
            from events e join work w on w.id=e.work join binding b on b.request=json_extract(w.body,'$.request_id')
            where e.closed=0 and e.sent=0 and e.claimed=0 order by e.id limit 100""")
                ]
            }
        if m == "sent":
            query("update events set sent=1 where id=?", a["event_id"])
            return {"ok": True}
        if m in ("project_brief", "list_work", "claim_events"):
            name = a["project"]
            proj = project(name)
            if m == "claim_events":
                rows = [
                    dict(r)
                    for r in query(
                        "select * from events where project=? and closed=0 and claimed<? order by id limit 50",
                        name,
                        stamp() - 300,
                    )
                ]
                for r in rows:
                    query("update events set claimed=? where id=?", stamp(), r["id"])
                return {"events": rows}
            rows = [
                summary(w) for w in works(name) if not a.get("state") or w["state"] == a["state"]
            ]
            if m == "list_work":
                return {"items": rows[:200], "count": len(rows)}
            return dict(
                project=proj,
                model=policy()["model"],
                latest=rows[:20],
                pending=[
                    r["id"]
                    for r in rows
                    if r["state"] in ("failed", "review", "uncertain", "blocked")
                ],
                decisions=[
                    json.loads(r[0])
                    for r in query(
                        "select body from decisions where project=? order by id desc limit 10", name
                    )
                ],
            )
        key = a.get("request_id")
        digest = sha(dump([m, a]).encode())
        if key:
            r = query("select * from requests where id=?", key).fetchone()
            if r:
                require(r["hash"] == digest, "request_id already used with different content")
                return dict(json.loads(r["response"]), replayed=True)
        result = mutate(m, a)
        if key:
            query(
                "insert into requests values(?,?,?,?,?)",
                key,
                digest,
                a.get("project", result.get("project")),
                result.get("work_id"),
                dump(result),
            )
        return result


def do_codex(w):
    wid = w["id"]

    def emit(event, data):
        with tx():
            current = work(wid)
            if event in ("thread", "turn"):
                current.update(data)
            if event == "rerouted":
                current["rerouted"] = data
            current["last_event"] = [event, data]
            save(current)
            with (folder(w) / "events.jsonl").open("a") as f:
                print(dump([stamp(), event, data]), file=f)

    p = policy()
    task = {
        k: w[k]
        for k in ("effort", "effort_reason", "prompt", "sandbox", "cwd", "thread_id")
        if k in w
    }
    require(w.get("backend") == p["backend"], "Backend changed while queued. Review and resubmit.")
    if w.get("parent") and work_parent_model(w) != p["model"]:
        task.pop("thread_id", None)
    task["prompt"] += "\nAcceptance checks\n" + "\n".join(w["acceptance"])
    if w.get("parent") and not task.get("thread_id"):
        with tx():
            parent = work(w["parent"])
        task["prompt"] += (
            "\nPrevious task\n"
            + parent["prompt"]
            + "\nPrevious report directory: "
            + parent["artifacts"]
        )
    with tx():
        current = work(wid)
        current.update(model=p["model"], policy_sha256=sha(dump(p).encode()))
        save(current)
    require(
        Path(task["cwd"]).resolve() == Path(task["cwd"]), "Workspace changed after registration"
    )
    result = cx.run(p, task, emit, stops[wid])
    with tx():
        current = work(wid)
        if current["state"] == "cancelling":
            return save(current, "cancelled")
        atomic(folder(current) / "report.md", result.pop("text"))
        current.update(result)
        save(current, "review")


def work_parent_model(w):
    with tx():
        return work(w["parent"]).get("model")


def gpu_step(w):
    wid = w["id"]
    manifest = w["manifest"]
    remote = w["remote_dir"]
    out = folder(w)
    spec = w.get("launch_spec") or dict(
        remote_dir=remote, argv=[manifest["python"], "-I", "-u", "lb-run.py"]
    )
    if not w.get("sent_at"):
        if w["state"] == "cancelling":
            with tx():
                return save(work(wid), "cancelled")
        require(
            manifest["python"] == policy()["remote_python"],
            "Remote interpreter changed. Prepare a new job.",
        )
        info = gpu.probe()
        slot = next((g for g in info["gpus"] if g["index"] == manifest["gpu_index"]), None)
        require(slot is not None, "GPU index unavailable")
        require(manifest["min_free_mib"] <= slot["total_mib"], "Request exceeds GPU capacity")
        if (
            slot["free_mib"] < manifest["min_free_mib"]
            or (slot.get("utilization_pct") or 0) > 25
            or info["free_disk_bytes"] < 1024**3
        ):
            with tx():
                c = work(wid)
                if c["state"] == "cancelling":
                    return save(c, "cancelled")
                c.update(
                    wait="Waiting for GPU memory, low load and disk capacity", next=stamp() + 60
                )
                return save(c, "queued")
        inp = out / "inputs"
        require(
            sha((inp / "lb-manifest.json").read_bytes()) == w["digest"]
            and sha((inp / "lb-run.py").read_bytes()) == manifest["wrapper"],
            "Manifest or runner changed",
        )
        for f, d in manifest["inputs"].items():
            require(sha((inp / f).read_bytes()) == d, "Input changed: " + f)
        upload = gpu.stage(
            str(inp), list(manifest["inputs"]) + ["lb-manifest.json", "lb-run.py"], remote
        )
        with tx():
            c = work(wid)
            if c["state"] == "cancelling":
                return save(c, "cancelled")
            c.update(sent_at=stamp(), upload=upload, launch_spec=spec)
            c.pop("wait", None)
            save(c, "submitted")
        receipt = gpu.start(wid, spec)
    else:
        if w["state"] == "cancelling" and not w.get("stop_sent"):
            gpu.cooperative_stop(remote)
            with tx():
                c = work(wid)
                c.update(stop_sent=True)
                save(c)
        receipt = gpu.status(wid)
        if (
            receipt["state"] == "missing"
            and not w.get("receipt")
            and not w.get("status_only")
            and w["state"] == "submitted"
        ):
            receipt = gpu.start(wid, spec)
    rs = receipt["state"]
    with tx():
        c = work(wid)
        if c.get("confirmed_pid") and receipt.get("pid") not in (None, c["confirmed_pid"]):
            c["error"] = "Remote process identity changed. Check the job manually."
            return save(c, "uncertain")
        if receipt.get("pid"):
            c["confirmed_pid"] = receipt["pid"]
            c["last_verified_receipt"] = receipt
        c["receipt"] = receipt
        c.pop("error", None)
        if rs != "succeeded":
            c.pop("retry", None)
        c["next"] = stamp() + (3 if stamp() - c["sent_at"] < 90 else 30)
        if rs in ("unknown", "missing", "conflict"):
            c["error"] = "Remote state uncertain. Check the original receipt before taking action."
            return save(c, "uncertain")
        if rs in ("starting", "running"):
            return save(
                c,
                "cancelling"
                if c["state"] == "cancelling"
                else ("running" if rs == "running" else "submitted"),
            )
        if rs != "succeeded" or receipt.get("exit_code") != 0:
            return save(
                c,
                "cancelled" if c.get("stop_sent") and receipt.get("exit_code") == 130 else "failed",
            )
        save(c, "fetching")
    dest = out / "results"
    results = [
        gpu.fetch(wid, remote, n, str(dest))
        for n in ["lb-env.json", "lb-exit.json"] + manifest["outputs"]
    ]
    env = json.loads((dest / "lb-env.json").read_text())
    ex = json.loads((dest / "lb-exit.json").read_text())
    require(
        env["manifest"] == manifest
        and ex["returncode"] == 0
        and not ex["missing"]
        and all(i["bytes"] for i in results),
        "Evidence did not match submitted job",
    )
    atomic(out / "output.log", gpu.logs(wid, 500))
    with tx():
        c = work(wid)
        c["results"] = results
        c.pop("retry", None)
        save(c, "review")


def process(w):
    wid = w["id"]
    try:
        if w["kind"] == "gpu":
            with gpu.target(w["manifest"]["ssh_host"]):
                gpu_step(w)
        else:
            do_codex(w)
    except Exception as exc:
        with tx():
            c = work(wid)
            c["error"] = str(exc)[:1600] or type(exc).__name__
            if w["kind"] == "gpu":
                retry = c.get("retry", 0) + 1
                c.update(retry=retry, next=stamp() + min(300, 5 * 2 ** min(retry, 6)))
                if (
                    isinstance(exc, ValueError)
                    and (not c.get("sent_at") or c["state"] == "fetching")
                ) or (c["state"] in ("fetching", "staging") and retry >= 3):
                    save(c, "blocked")
                elif c["state"] == "cancelling" and not c.get("sent_at"):
                    save(c, "cancelled")
                else:
                    if retry == 3:
                        query(
                            "insert into events(project,work,created,state) values(?,?,?,?)",
                            c["project"],
                            wid,
                            stamp(),
                            "ssh_error",
                        )
                    save(c, None if c.get("sent_at") else "queued")
            else:
                save(c, "cancelled" if c["state"] == "cancelling" else "failed")
    finally:
        with mutex:
            active.discard(wid)
            stops.pop(wid, None)


def schedule():
    with tx():
        if shutdown_requested.is_set():
            return
        allw = [
            json.loads(r[0])
            for r in query(
                "select body from work where state in ('queued','running','submitted','staging','cancelling','fetching','uncertain') order by rowid desc"
            )
        ]
        running = sum(w["kind"] == "codex" and w["id"] in active for w in allw)
        busy = any(
            w["kind"] == "gpu"
            and (
                w["state"]
                in ("staging", "submitted", "running", "cancelling", "fetching", "uncertain")
                or w["id"] in active
            )
            for w in allw
        )
        for w in reversed(allw):
            wid = w["id"]
            if wid in active or w.get("next", 0) > stamp():
                continue
            if w["state"] == "queued":
                if project(w["project"])["paused"]:
                    continue
                deps = []
                for key in w["depends_on"]:
                    prev = work(key)
                    while prev.get("successor"):
                        prev = work(prev["successor"])
                    deps.append(prev["state"])
                if any(s in ("rejected", "cancelled") for s in deps):
                    w["error"] = "Dependency ended without acceptance. Revisit the plan."
                    save(w, "blocked")
                    continue
                if any(s != "accepted" for s in deps):
                    continue
                if w["kind"] == "codex":
                    if running >= policy()["max_concurrent_codex_turns"]:
                        continue
                    running += 1
                    stops[wid] = threading.Event()
                    save(w, "running")
                else:
                    if busy:
                        continue
                    busy = True
                    save(w, "staging")
            elif w["kind"] != "gpu" or w["state"] not in (
                "staging",
                "running",
                "submitted",
                "fetching",
                "cancelling",
            ):
                continue
            active.add(wid)
            threading.Thread(target=process, args=(w,), daemon=True).start()


def backup():
    # Keep one verified metadata snapshot per day for the last seven backup days.
    dest = HOME / "backups"
    dest.mkdir(mode=0o700, exist_ok=True)
    target = dest / time.strftime("ledger-%Y-%m-%d.db")
    if target.exists():
        return
    tmp = target.with_suffix(".tmp")
    source = sqlite3.connect(HOME / "ledger.db")
    copy = sqlite3.connect(tmp)
    try:
        source.backup(copy)
        copy.execute("pragma journal_mode=delete")
        require(copy.execute("pragma quick_check").fetchone()[0] == "ok", "Ledger backup invalid")
    finally:
        source.close()
        copy.close()
    tmp.replace(target)
    for old in sorted(dest.glob("ledger-????-??-??.db"))[:-7]:
        old.unlink()


def loop():
    last_backup = 0
    while True:
        try:
            if shutdown_requested.is_set():
                return
            schedule()
            if time.monotonic() > last_backup:
                last_backup = time.monotonic() + 3600
                backup()
        except Exception:
            traceback.print_exc()
        time.sleep(1)


shutdown_requested = threading.Event()


class RPC(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(10)
            msg = json.loads(self.rfile.readline(512 * 1024))
            if msg["method"] == "_stop":
                with tx():
                    require(
                        not active
                        and not query(
                            "select 1 from work where state in ('running','staging','cancelling','submitted','fetching')"
                        ).fetchone(),
                        "Active workers. Wait for them to finish first.",
                    )
                    shutdown_requested.set()
                    out = {"result": {"stopping": True}}
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                out = {"result": dispatch(msg["method"], msg["params"])}
        except Exception as exc:
            out = {"error": str(exc)[:2000] or type(exc).__name__}
        self.wfile.write((dump(out) + "\n").encode())


def serve():
    os.umask(0o077)
    validate_location()
    policy()
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    guard = (HOME / "daemon.lock").open("a")
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    init()
    Path(SOCKET).unlink(missing_ok=True)
    with socketserver.ThreadingUnixStreamServer(SOCKET, RPC) as server:
        server.daemon_threads = True
        threading.Thread(target=loop, daemon=True).start()
        try:
            server.serve_forever(poll_interval=0.15)
        finally:
            shutdown_requested.set()
            Path(SOCKET).unlink(missing_ok=True)
            guard.close()

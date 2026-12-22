# Install and use LabBaton

[中文](guide.zh-CN.md) · [Overview](../README.md) · [AI installer](../AI_INSTALL.md)

## 1. Install in a new virtual environment

The controller needs macOS or Linux, Python 3.10+ with venv and pip, SQLite with JSON support, and a local filesystem with Unix sockets. Native Windows is not supported. The remote worker is optional. No database server or public port is needed.

Clone this repository or extract its ZIP, then open a shell at the directory containing `pyproject.toml`. Use a stable installation path if you plan to connect a desktop client.

```sh
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
labbaton --version
labbaton demo
```

Install from the checked-out source, including the dot after `install`. For an offline install with a wheel built on another machine, use `python -m pip install --no-index /path/to/labbaton-0.2.0-py3-none-any.whl`. Build one with `python -m pip wheel --no-deps . -w dist`.

`demo` uses disposable storage, verifies deduplication and exercises two simulated turns including rework. It should report `accepted`, `same_thread: true` and zero remote calls. It does not evaluate research quality.

## 2. Create private state and start the service

```sh
labbaton init
labbaton doctor
labbaton start
labbaton status
labbaton tools
```

The default state directory is `~/.local/share/labbaton`. To override it, export `LABBATON_HOME` as a short, dedicated absolute path **outside repositories** before initialization. Use the same variable in every client shell. The directory must be private to your user (0700). Initialization preserves existing settings. Keep the whole directory private.

`doctor` checks local paths and policy without invoking Codex or SSH. `start` detaches the service for this login. Use `serve` instead for foreground operation under a process manager. Login startup is opt-in. The dashboard path printed by `status` points to a local HTML file, refreshed every 30 seconds when unfiltered.

### Keep personal settings in one private directory

`LABBATON_HOME` holds `policy.json`, optional `personal/` overrides, the ledger, workspaces, backups, logs and dashboard. Starting with 0.2.0, initialization and service startup reject state directories inside Git worktrees. Use a regular installation in a stable environment so edits to a checkout cannot change a running worker. SSH and Codex retain their own credentials. Desktop clients require separate registration files and a copy of the skill. Keep those files private as well.

For a Chinese dashboard and notifications, create `personal/desktop.json` under the private directory before the first start. English is the default.

```json
{"language": "zh-CN"}
```

Optional keys `server_name`, `skill_name` and `events_name` control MCP, skill and event registration names. Defaults are `labbaton`, `labbaton` and `labbaton-events`. Use up to 63 ASCII letters, numbers, underscores or hyphens, starting with a letter or number. A full `personal/SKILL.md` overrides the packaged skill. Set its YAML `name` to match `skill_name`. Installation copies it into the desktop client. After changing language or skill contents, reinstall the integration, restart the idle daemon and reload the client. Remove registrations under the old names before renaming them. Avoid using two schedulers on one GPU.

### Optional macOS login startup

From a GUI login, run the commands below after initialization in place of manual `start`. If a detached daemon is already running, wait for work to finish, run `labbaton stop` and verify exit first. The last command checks actual queue readiness.

```sh
labbaton autostart install
labbaton autostart status
labbaton status
```

One managed instance per macOS user is supported. The LaunchAgent binds the current interpreter and state directory. It does not read shell startup scripts. Prefer an absolute path for Codex. Logs stay under the private `logs/` directory. The agent retries abnormal exits. To resume after an intentional stop, run `autostart install` again. Before moving, upgrading or uninstalling, run `labbaton stop` when idle and then `labbaton autostart remove` once the daemon exits. This preserves research data. On Linux use `labbaton serve` with a process manager of your choice.

## 3. A complete first task

On a fresh demo instance, run the following from the repository root. The helper uses only a newly created sample directory under your home. It fails if the directory already exists. On a real backend, submitting a task uses your Codex account.

```sh
python - <<'PY'
import json, pathlib, shutil, subprocess, time, uuid

sample = pathlib.Path.home() / "labbaton-sample"
sample.mkdir(mode=0o700)
shutil.copyfile("examples/experiment.py", sample / "experiment.py")

def call(tool, **params):
    return json.loads(subprocess.check_output(
        ["labbaton", "call", tool, "-"], text=True, input=json.dumps(params)))

def key():
    return uuid.uuid4().hex

call("project_register", project="sample", request_id=key(),
     root=str(sample), goal="Check a deterministic experiment")
work = call("submit_task", project="sample", request_id=key(), sandbox="read-only",
            prompt="Read experiment.py using a read-only command. Do not execute it. Identify its seed.",
            effort="medium", effort_reason="One explicit seed with a direct source check",
            acceptance=["Cite the seed and source line."])
print("Work ID", work["work_id"])
for _ in range(30):
    record = call("inspect_work", work_id=work["work_id"])
    if record["state"] not in ("queued", "running"):
        print(record["state"], record.get("report",record.get("error","")))
        break
    time.sleep(1)
PY
```

A demo report explicitly says it simulated execution. A live review should find seed 42. A long-running task continues after the example stops polling. Use the ID printed above in place of `WORK_ID` in the following commands.

```sh
labbaton call inspect_work '{"work_id":"WORK_ID"}'
labbaton call project_brief '{"project":"sample"}'
```

Inspect the evidence. Use exactly one decision. Only accept the demo as a queue test.

```sh
labbaton call decide '{"work_id":"WORK_ID","verdict":"accept","reason":"Verified the simulated queue flow only."}'
```

For incomplete live results, choose `rework` instead. Set a fresh request ID, a precise gap and an effort reason. Rework returns a new work ID.

```sh
labbaton call decide '{"work_id":"WORK_ID","verdict":"rework","request_id":"sample-fix-01","reason":"Seed lacks a citation","prompt":"Use cat -n to cite the seed line. Do not run the script.","effort":"high","effort_reason":"Verify the source and reject unsupported claims."}'
```

Use a globally unique `request_id` for every new submission. On a lost response, retry **the same ID and identical payload**. That returns the original acknowledgement. Use `inspect_work` for current state. `depends_on` takes IDs from the same project and follows rework until acceptance. A `workspace-write` task starts with only the files listed in `files`. Inspect its `cwd` before integrating edits. A read-only task starts in the registered project directory. Register only trusted, non-hidden directories beneath your home.

<a id="codex"></a>
## 4. Enable Codex

Install and authenticate a compatible Codex CLI separately. Make sure `codex app-server --help` works. In the **local** policy file printed by `init`, replace these fields, preserving the other keys. Substitute an exact model ID supported by your account.

```json
{
  "backend": "codex",
  "model": "YOUR_MODEL_ID",
  "codex_bin": "codex"
}
```

Use an absolute executable path if the daemon cannot resolve the command. Do not paste an API key here. Check `labbaton doctor` and `labbaton call capabilities`. The latter uses the Codex catalog. If the executable was installed after startup, restart the idle daemon so it sees your updated PATH. Model settings are read before each turn. Finish queued work before switching backend.

Choose from the returned `efforts` array. The lead supplies an explicit choice and a short quality-based justification. The adapter checks the thread response and stops on a reported reroute or incompatible sandbox. It supports the OpenAI provider and regular single-turn efforts only. It cannot independently attest to a provider's internal execution. If the app-server protocol changes, check compatibility rather than disabling safeguards.

## 5. Connect Antigravity or another MCP client

```sh
labbaton antigravity install
labbaton antigravity status
```

The installer merges the `labbaton` stdio entry in `~/.gemini/config/mcp_config.json` and installs `skills/labbaton/SKILL.md` under that configuration root. Status checks files on disk. Reload the server or reopen Antigravity when convenient. Ask the local agent to run LabBaton's `status` and `project_brief` for `sample`. Live delivery depends on the client and its permissions.

For automatic return to the originating conversation, explicitly opt in with `labbaton antigravity install --notifications`. This adds a PostToolUse hook and enables a background Sidecar. The host must support root conversation IDs and `agentapi`. An event carries the project key and event IDs. Check pending work manually if the conversation is archived or the app is closed.

For another stdio MCP client, register the **absolute** path printed by `command -v labbaton` and a single argument `mcp`. Pass the same `LABBATON_HOME` when customized. The client starts a bridge. Start the daemon separately. Treat MCP clients as trusted operators.

## 6. Optional SSH GPU jobs

A single Linux worker requires OpenSSH access through a preconfigured alias, a verified host key, noninteractive authentication, Linux /proc, Python 3.10+ as python3, an NVIDIA GPU, nvidia-smi and a Python environment containing your workload dependencies. LabBaton does not create SSH keys or install remote libraries. The following **fictional** values are fields to merge into the private policy.

```json
{
  "ssh_host": "example-worker",
  "remote_base": "/srv/example/jobs",
  "remote_python": "/opt/example/bin/python",
  "gpu_index": 0,
  "min_free_mib": 4096
}
```

Set `ssh_host` to an empty string to disable remote access when idle. SSH and Codex are independent. Configuring SSH enables real execution even if the model backend is demo. Use only a trusted, restricted account. Do not change the alias, environment or remote root while jobs are active.

```sh
labbaton call gpu_probe
labbaton call prepare_experiment '{"project":"sample","request_id":"sample-prep-01","goal":"Verify remote artifact transport","entry":"experiment.py","files":["experiment.py"],"outputs":["metrics.json"]}'
```

Review the returned manifest, the frozen source under `artifacts/inputs`, destination, arguments and data permissions. Preparation does not upload files. Only after approval, replace both placeholders and submit. This sample writes a synthetic metric. It tests transport without running a training workload.

```sh
labbaton call run_experiment '{"work_id":"WORK_ID","request_id":"sample-run-01","digest":"MANIFEST_DIGEST","review":"I checked the synthetic input, entry and destination."}'
labbaton call inspect_work '{"work_id":"WORK_ID","tail":30}'
```

- The entry must be a foreground Python script that waits for all its children. Pass individual parameters in `args`. Use `source_work_id` to stage from an accepted writable Codex workspace.
- Explicit input files are capped at 256 and 30 MiB total. Declare 1–16 nonempty results up to 64 MiB each. Use relative paths without hidden components or links. Names beginning with `lb-` are reserved. Keep datasets and weights remote.
- The scheduler admits one remote experiment at a time, checking free memory, utilization and disk space. This is not a GPU reservation across other users. Remote runs use the SSH account's privileges. There is no local training fallback.
- `receipt.pid` is the remote supervisor. The log lives at `~/.local/state/labbaton/jobs/<work_id>/output.log` on the worker. Check exit code, `results/lb-env.json`, `results/lb-exit.json` and the declared outputs before acceptance. A successful exit cannot establish a scientific claim.

## 7. Recovery and removal

| Symptom or goal | Action |
| --- | --- |
| Missing socket | Check the active environment, `LABBATON_HOME`, `labbaton doctor`, `labbaton start` and private `service.log`. |
| Queued tasks | Check project pause, prerequisite acceptance, free memory and the other running job. |
| Lost SSH connection | Inspect the **same** ID. For an ambiguous previously submitted job, use `control` with `action=reconcile`. Do not create a replacement ID until you establish the outcome. |
| Need to pause or cancel | `labbaton call control '{"project":"sample","action":"pause"}'` blocks new dispatch. Use `resume` to undo. Add `work_id` with `action=cancel` to request cancellation and verify exit. |
| Restart or interrupted turn | Remote jobs are checked by ID. Interrupted Codex work becomes `uncertain`. Inspect its files and thread before deciding. Checkpointing is up to the training script. |
| Keep evidence | Back up the private state directory and artifacts when idle. Daily SQLite copies cover the last seven backup days of metadata only. |

To uninstall, finish active work first. Remove integrations from the same environment before moving or deleting it. If you did not install Antigravity support, skip the first command.

```sh
labbaton antigravity remove
labbaton stop
# Only for a managed macOS installation
# labbaton autostart remove
python -m pip uninstall labbaton
```

This preserves user data and remote jobs. For an upgrade, remove the managed integration, stop the idle daemon, install the new source with `python -m pip install --upgrade .`, run `labbaton demo`, start the daemon and reinstall the integrations you use.

# LabBaton

**Install with an AI agent.** Ask your agent to read [AI_INSTALL.md](AI_INSTALL.md) and install LabBaton for you. Send it this repository’s URL and the prompt below.

> Read AI_INSTALL.md at the root of the linked repository. Install LabBaton in its own virtual environment and run the offline demo. Leave my current services and projects untouched. Report what passed before connecting any live accounts or servers.

[简体中文](README.zh-CN.md) · [Install and run](docs/guide.md) · [AI installation guide](AI_INSTALL.md) · [MIT](LICENSE)

LabBaton lets a lead agent coordinate Codex tasks and optional experiments on a Linux GPU host. A local queue keeps the task, evidence and review decision together, even across conversations.

For example, ask a lead agent to compare two algorithms. It can delegate the implementations to separate Codex workspaces, freeze the inputs for a remote run, then send the results for independent review. An experiment that contradicts the hypothesis can still pass review.

```mermaid
flowchart LR
  A["Lead agent / MCP or CLI"] --> B["LabBaton · local queue"]
  B --> C["Codex tasks"]
  B --> D["Optional SSH GPU jobs"]
  C --> E["Reports and artifacts"]
  D --> E
  E --> F{"Review"}
  F -->|Rework| B
  F -->|Accept| G["Decision and evidence"]
```

## Try the queue in a minute

Use **macOS or Linux with Python 3.10+**. Download the source from **Code → Download ZIP** or clone the repository. Open a terminal in the folder containing `pyproject.toml`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
labbaton demo
```

The demo uses a temporary home. It submits a synthetic task twice, verifies deduplication, requests a revision on the same thread, and accepts it. Look for `"state": "accepted"`, `"turns": 2` and `"remote_calls": 0`. It needs no credentials, model, SSH access or GPU. The package has no third-party runtime dependencies. Pip may download build tools.

## Start a persistent queue

```sh
labbaton init
labbaton doctor
labbaton start
labbaton status
```

The first run creates a private policy under `~/.local/share/labbaton/`. The default worker is a **simulation**. The status response includes a local dashboard path. To delegate real work, [configure Codex](docs/guide.md#codex) with a model your account can access.

| Capability | How it works |
| --- | --- |
| Delegate and revise | Each task specifies acceptance checks, reasoning effort and a reason. Rework keeps the original evidence and resumes the appropriate thread. |
| Separate execution from review | Dependent tasks wait for acceptance. Inspect reports, inputs, receipts and artifacts before deciding. |
| Run remote experiments | Opt in to one SSH target. Review the frozen manifest before submission. Track a supervisor PID, fetch small results and leave large checkpoints on the host. |
| Resume a project | SQLite stores work IDs, dependencies, events and research decisions. Reconcile ambiguous jobs by ID before retrying. |

**Keep personal settings outside the checkout.** Choose a model, SSH target, local skill and dashboard language in one private state directory. macOS users can opt into startup at login and recovery after a crash. See [private settings and login startup](docs/guide.md#keep-personal-settings-in-one-private-directory).

## Connect a lead agent

For a local Antigravity installation, run `labbaton antigravity install` to register the MCP server and Skill. Notifications require a separate opt-in. Other clients can launch `labbaton mcp` over stdio. The daemon must be running.

> Use LabBaton for this project. Have Codex inspect the evaluation script without executing it. Check how timeouts enter the denominator. Give me the evidence and any limitations before proposing a GPU run.

**Trust boundary.** Use trusted projects and clients only. The lead can submit work, read results and make decisions. Enabling SSH permits reviewed scripts to run with the remote account's privileges. The review step is a workflow check, not an operating-system sandbox. Keep configuration, logs and outputs private.

### Guides

- [Installation, Codex, Antigravity, SSH and troubleshooting](docs/guide.md)
- [中文安装与使用教程](docs/guide.zh-CN.md)
- [Instructions for an AI installing LabBaton](AI_INSTALL.md)
- [Security and privacy](SECURITY.md) · [Contributing and tests](CONTRIBUTING.md)

LabBaton is an independent project. Live integrations depend on compatible third-party tools. See the [MIT license](LICENSE).

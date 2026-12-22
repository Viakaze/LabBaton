# LabBaton · AI installation guide

[English instructions](#installation-contract) · [中文说明](#cn) · [Human guide](docs/guide.md) · [人工教程](docs/guide.zh-CN.md)

## Installation contract

You are installing LabBaton on behalf of the local user. Read this file before taking action. Respond in the user's language. Follow their requested scope. The safe default is an isolated package installation plus the offline demo. Installing software does not authorize model calls, remote jobs, automatic notifications or changes to unrelated services.

### 1. Establish scope and isolation

- Use the repository root containing `pyproject.toml`. Check the package name, source, applicable user instructions and Python version. Require macOS or Linux and Python 3.10+ with pip, venv and SQLite. Use an existing supported Python if available.
- Inspect only the relevant paths. Never display tokens, SSH keys, complete configuration files or authentication details. Do not copy a developer's settings, source machine paths, personal data or server information into the checkout.
- Check whether LabBaton is already installed. Leave a working installation, active daemon, ongoing experiments, existing virtual environments and other MCP servers untouched. A second instance must have its own environment and private absolute `LABBATON_HOME` outside the repository. Never repurpose a nonempty directory. Keep the Unix socket path below 103 bytes.
- If the user only requested a trial, stop after the offline demo. If they requested a persistent installation, continue through the local checks. Enable specific live integrations only within explicit user authorization.

### 2. Install and exercise the offline queue

Use a fresh virtual environment. The example assumes `.venv` is absent. If it exists, choose an unused directory and substitute that path throughout. Use a stable location for desktop integration. Do not run with sudo or install into system Python.

```sh
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/labbaton --version
.venv/bin/labbaton demo
```

A successful demo returns `backend=demo`, `state=accepted`, `deduplicated=true`, `same_thread=true`, `turns=2` and `remote_calls=0`. It uses temporary state even when a live service exists. If it fails, do not switch to a real worker to work around it. Inspect the error, verify the installed interpreter and package assets, then retry offline.

### 3. Persistent service, when requested

For a new default installation, use the commands below. If the default is occupied and a second installation was requested, export a separate absolute `LABBATON_HOME` first and retain it across all steps. Do not modify global shell settings without authorization.

```sh
.venv/bin/labbaton init
.venv/bin/labbaton doctor
.venv/bin/labbaton start
.venv/bin/labbaton status
.venv/bin/labbaton tools
```

Check for demo mode and disabled SSH on a fresh instance. Confirm the dashboard file exists and the tool list includes `submit_task`, `inspect_work` and `decide`. This is a detached local process, not a login service. Do not force a restart. If a daemon is already serving the same state, do not take control of it.

### 4. Optional, independent integrations

| User request | Authorized setup | Verification |
| --- | --- | --- |
| Live Codex | Check the user's installed Codex CLI. Change only the selected instance's private policy, preserving other fields. Use backend `codex`, a user-selected model ID and a resolvable `codex_bin`. Never manufacture credentials or silently choose another model. | With authorization to query the account, run `.venv/bin/labbaton call capabilities`. List supported efforts. A catalog lookup is not an inference test. |
| Antigravity | Check `.venv/bin/labbaton antigravity status` first. Use `.venv/bin/labbaton antigravity install` for MCP and Skill. Respect merge conflicts. | Check status again. Verify MCP and Skill flags. If requested, test `status` from the client. Do not terminate an active desktop session. |
| Automatic notifications | Explain the PostToolUse hook, background Sidecar and original conversation delivery. Only if requested, use `.venv/bin/labbaton antigravity install --notifications`. | Check notifications on disk. A live test requires explicit permission to create a test task and deliver a message. |
| SSH GPU | Obtain an approved existing SSH alias, absolute remote base, Python interpreter, GPU index and memory requirement. Merge those keys into the private policy. Never ask for private key contents, create a tunnel, disable host checks or guess a host. | Only with permission, run `.venv/bin/labbaton call gpu_probe`. A probe is not training. Never upload or start a job solely to prove installation. |

SSH operates independently of model selection. Setting the model backend to demo does not disable a configured remote worker. If a credential or required host key is missing, leave that integration disabled and complete the independent local steps.

### 5. Handoff and rollback

Report the installed version, environment location, active state path, demo result, daemon status and each integration's verified scope. Provide the next command in the user's language. Redact personal paths, hostnames and logs in any public report. Never upload private state, especially `integration-backups`.

If rollback was requested, remove only registrations created by this installation using `.venv/bin/labbaton antigravity remove`, then use `.venv/bin/labbaton stop` for an idle daemon you started. Uninstall this package from its own environment with `.venv/bin/python -m pip uninstall labbaton`. Preserve research data, remote jobs, existing environments and unrelated configuration.

<a id="cn"></a>
## 中文说明

用户可以直接把下面这段话交给本机 AI。

> 按当前仓库 AI_INSTALL.md 安装 LabBaton。先检查现有环境，用独立虚拟环境完成离线演示。需要长期使用时初始化并启动本机服务。不要打断现有任务。只有我明确指定的 Codex、Antigravity、通知或 SSH GPU 集成才启用。不要提交实际训练。最后用中文报告每项验证结果和后续使用方法。

安装 AI 请遵循上面的完整流程。首次安装默认使用离线模拟，绝不复用其他实例的状态目录。若已有服务，请保留它并选择新的虚拟环境和仓库外私有目录。默认不启用通知，不更改 SSH 或账号登录设置。配置后要分别说明哪些步骤只验证了磁盘文件、哪些已连通、哪些尚未进行真实调用。不要将密钥、私有路径、服务器地址、备份、日志或个人数据写进仓库。详见[中文教程](docs/guide.zh-CN.md)。

# LabBaton 安装与使用教程

[English](guide.md) · [项目简介](../README.zh-CN.md) · [给 AI 的安装说明](../AI_INSTALL.md)

## 1. 建立独立环境

本机需要 macOS 或 Linux、Python 3.10 及以上、venv、pip、支持 JSON 的 SQLite 和可使用 Unix 套接字的本地文件系统。当前不支持原生 Windows。无需数据库服务器、公网端口或 GPU 即可试用。

克隆仓库，或在 GitHub 上选择 Code → Download ZIP 并解压。进入包含 `pyproject.toml` 的文件夹。若打算长期接入桌面客户端，请选一个以后不会随意移动的位置。

```sh
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
labbaton --version
labbaton demo
```

安装命令末尾的点代表当前源码目录。构建时 pip 可能下载工具。离线安装可预先在联网机器上执行 `python -m pip wheel --no-deps . -w dist`，把生成的 wheel 转移到目标机，再运行 `python -m pip install --no-index /path/to/labbaton-0.2.0-py3-none-any.whl`。

`demo` 在一次性临时目录中验证两轮模拟执行、重复提交去重和同线程返工。成功输出应有 `accepted`、`same_thread: true` 和零次远端调用。此时没有进行科学实验或推理。

## 2. 初始化并启动服务

```sh
labbaton init
labbaton doctor
labbaton start
labbaton status
labbaton tools
```

默认目录为 `~/.local/share/labbaton`。如需自定义，请在初始化前将 `LABBATON_HOME` 设成简短、独立、**位于所有代码仓库之外**的绝对路径。后续所有客户端保持一致。目录需归当前用户所有且权限为 0700。重复初始化不会覆盖已有策略。

`doctor` 只检查本机环境与策略。`start` 启动当前用户的后台进程，`serve` 可供进程管理器以前台方式启动。默认不修改登录项。用浏览器打开 `status` 返回的 dashboard 路径，可筛选任务。未筛选时每 30 秒重载一次。

### 一个私有目录管理个人设置

`LABBATON_HOME` 集中保存 `policy.json`、可选的 `personal/`、账本、任务工作区、备份、日志和看板。从 0.2.0 起，初始化与服务启动会拒绝 Git 工作区内的状态目录。程序通过普通安装与开发目录分离，请勿用可编辑安装运行长期任务。SSH 和 Codex 继续管理各自的凭据，桌面集成会在客户端要求的位置写入注册项和 Skill 副本。不要提交这些文件。

需要中文看板和通知时，在私有目录新建 `personal/desktop.json`，填入以下内容。该步骤可在第一次启动前完成。

```json
{"language": "zh-CN"}
```

可选键 `server_name`、`skill_name`、`events_name` 分别控制 MCP、Skill 和事件集成名称。默认依次为 `labbaton`、`labbaton`、`labbaton-events`，名称仅用字母、数字、下划线和短横线，首位为字母或数字，最多 63 个字符。若需自定义主控规则，将完整的 Skill 写入 `personal/SKILL.md`，文件开头的 YAML 中 `name` 必须与 `skill_name` 一致。安装器会将它复制到桌面客户端。文件或语言更新后重新执行集成安装，空闲时重启服务并重新加载客户端。改名时先移除旧注册。不要让两个调度器同时使用同一张 GPU。

### macOS 可选登录启动

图形登录用户在初始化后可用以下命令代替手动 `start`。若已启动独立进程，等任务结束后执行 `labbaton stop` 并确认退出。安装后检查最后一条命令确实返回队列状态。

```sh
labbaton autostart install
labbaton autostart status
labbaton status
```

每个 macOS 用户可托管一个实例。登录启动项绑定当前解释器和状态目录，启动时不加载终端配置，建议为 Codex 填写绝对路径。日志位于私有目录内的 `logs/`。异常退出后系统会尝试拉起，主动停止后可再次执行 `autostart install`。移动环境、升级或卸载前，先在空闲时执行 `labbaton stop`，退出后再执行 `labbaton autostart remove`。该操作保留研究数据。Linux 用户可使用 `labbaton serve` 交由自己的进程管理器托管。

## 3. 跑通第一个任务

在刚初始化的演示环境中，从仓库根目录执行以下示例。它只使用新建的样例目录。如果该目录已经存在，请改用新目录并同步修改示例中的路径。切换为真实后端后，提交任务会消耗 Codex 账号额度。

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

演示报告会明确标明模拟执行。真实 Codex 若正确读取样例，应找到随机种子 42。示例最多轮询约 30 秒，超时后后台任务仍会继续。将下列 `WORK_ID` 替换为命令输出中的工作编号。

```sh
labbaton call inspect_work '{"work_id":"WORK_ID"}'
labbaton call project_brief '{"project":"sample"}'
```

核对报告和验收要求后，在接受、拒绝、返工中选择一项。演示模式只验收调度流程。

```sh
labbaton call decide '{"work_id":"WORK_ID","verdict":"accept","reason":"Verified the simulated queue flow only."}'
```

如果真实任务缺少证据，可以改选返工。指定新的请求号、缺失内容、纠正要求、思考强度和理由。返工会得到新的工作编号。

```sh
labbaton call decide '{"work_id":"WORK_ID","verdict":"rework","request_id":"sample-fix-01","reason":"Seed lacks a citation","prompt":"Use cat -n to cite the seed line. Do not run the script.","effort":"high","effort_reason":"Verify the source and reject unsupported claims."}'
```

每项新请求应使用全局唯一的 `request_id`。丢失回执时用**原编号和完全相同的参数**重试，只会得到初次回执。用 `inspect_work` 查询当前进度。`depends_on` 填写同项目的前置工作编号，前置任务返工后会跟踪新尝试，直到其被接受。

注册项目要选用户主目录内的具体、非隐藏项目文件夹。只读任务从注册目录开始，允许静态查看源码。`workspace-write` 只复制 `files` 列出的文件到独立工作区。查看返回的 `cwd`，核对修改后再合并到自己的项目。

<a id="codex"></a>
## 4. 启用真实 Codex

先单独安装并登录兼容的 Codex CLI，确认 `codex app-server --help` 可以使用。打开 `init` 输出的本机私有 `policy.json`，修改下面几个字段并保留其余键。将模型占位符换成自己账号能用的准确模型标识。

```json
{
  "backend": "codex",
  "model": "YOUR_MODEL_ID",
  "codex_bin": "codex"
}
```

后台进程如找不到命令，将 `codex_bin` 改为可执行文件绝对路径。不要把密钥填进配置。运行 `labbaton doctor` 和 `labbaton call capabilities` 进行检查，后者会查询 Codex 模型目录。若启动后才安装 CLI，可以在没有活动任务时重启调度器，以便读取新 PATH。模型标识每轮重新读取，切换执行后端前请先处理完队列中的任务。

主控在返回的 `efforts` 中按研究质量选择强度，每轮说明依据。适配器检查线程回显。如果收到模型改派事件或沙箱不符合要求，会终止执行。当前只支持 OpenAI 提供方和常规单轮档位。客户端不能独立证明服务端底层模型身份。App Server 接口变更时应检查版本兼容性，保留权限检查。

## 5. 接入 Antigravity 或其他 MCP 客户端

```sh
labbaton antigravity install
labbaton antigravity status
```

安装器会合并 `~/.gemini/config/mcp_config.json` 中的 `labbaton` 服务项，并在同一配置目录安装 `skills/labbaton/SKILL.md`。状态命令检查磁盘文件。选择不影响现有工作的时间重新加载 MCP 或重新打开 Antigravity。让本机主控调用 LabBaton 的 `status` 和 `project_brief` 查询 `sample` 项目，验证客户端实际可用。

如需自动通知，单独运行 `labbaton antigravity install --notifications`。它会添加 PostToolUse 钩子并启用后台 Sidecar。客户端需要支持根会话编号及 `agentapi`。通知传递项目短名和事件编号。应用关闭、会话归档或权限不足时，重新打开项目后主动检查待验收工作。

其他 stdio MCP 客户端填写 `command -v labbaton` 输出的绝对路径，参数列表为 `["mcp"]`。若自定义状态目录，传入同一个 `LABBATON_HOME`。MCP 客户端只启动桥接进程，调度服务仍需单独启动。只接入可信客户端。

## 6. 可选的 SSH GPU 实验

需要一个已配置且可非交互登录的 OpenSSH 别名，预先核实主机密钥。服务器需为带 /proc 的 Linux，提供 Python 3.10 及以上的 python3、NVIDIA GPU、nvidia-smi 和已装好任务依赖的 Python 解释器。LabBaton 不自动创建 SSH 密钥或安装远端依赖。

以下均为**虚构示例**。请在私有配置中按自己的环境填写这几个字段。

```json
{
  "ssh_host": "example-worker",
  "remote_base": "/srv/example/jobs",
  "remote_python": "/opt/example/bin/python",
  "gpu_index": 0,
  "min_free_mib": 4096
}
```

空闲时将 `ssh_host` 设为空字符串可禁用远端。SSH 和模型后端相互独立，**即使模型仍为 demo，显式配置 SSH 后也可以提交真实远端作业**。运行过程中不要改变主机别名、远端解释器或根目录。

```sh
labbaton call gpu_probe
labbaton call prepare_experiment '{"project":"sample","request_id":"sample-prep-01","goal":"Verify remote artifact transport","entry":"experiment.py","files":["experiment.py"],"outputs":["metrics.json"]}'
```

准备阶段只冻结本机输入。检查清单、`artifacts/inputs` 下的实际源码、目标目录、参数和上传权限。确认后才将工作编号和清单摘要替换到下列命令中并提交。示例仅生成合成指标，用于验证回传，不训练模型。

```sh
labbaton call run_experiment '{"work_id":"WORK_ID","request_id":"sample-run-01","digest":"MANIFEST_DIGEST","review":"I checked the synthetic input, entry and destination."}'
labbaton call inspect_work '{"work_id":"WORK_ID","tail":30}'
```

- 入口为前台 Python 程序，必须等待子任务全部退出。`args` 用字符串数组逐项传参。可通过 `source_work_id` 选择已验收的可写 Codex 工作区。
- 显式输入最多 256 个文件，共 30 MiB。声明 1 至 16 个非空输出，每个最多 64 MiB。使用不含隐藏路径及链接的相对文件名，`lb-` 开头的名称由系统保留。大型数据和权重留在远端。
- 同一调度器一次运行一个远端实验。提交前检查剩余显存、GPU 利用率和磁盘空间，无法为其他用户或程序预留显存。远端脚本使用 SSH 账号权限，需自行审核。服务器不可用时不自动转本地训练。
- `receipt.pid` 为远端总控 PID，日志位于服务器 `~/.local/state/labbaton/jobs/<work_id>/output.log`。验收时核对退出码、`results/lb-env.json`、`results/lb-exit.json` 和声明的产物。退出成功只代表执行结果，科学结论需独立核查。

## 7. 排障、恢复与卸载

| 现象或目标 | 处理方式 |
| --- | --- |
| 找不到套接字 | 核对虚拟环境和 `LABBATON_HOME`，运行 `labbaton doctor`、`labbaton start`，检查私有 `service.log`。 |
| 任务一直排队 | 检查项目是否暂停、前置任务是否已验收、显存是否够用、其他实验是否仍在运行。 |
| SSH 短暂中断 | 用原工作编号检查。已提交但状态模糊时使用 `control` 的 `reconcile` 核对，确认结果前不要换号重提。 |
| 暂停或取消 | `labbaton call control '{"project":"sample","action":"pause"}'` 暂停新派单，`resume` 恢复。取消单项任务需加 `work_id` 和 `action=cancel`，并确认退出。 |
| 服务重启 | 远端按原号核查。中断的 Codex 轮次标为 `uncertain`，先检查工作区和线程。训练检查点由实验脚本自行保存。 |
| 备份成果 | 空闲时备份状态目录和实际产物。自动备份只含最近七个备份日的数据库元数据。 |

卸载前请先处理完活动任务。在原虚拟环境中移除集成后再卸载软件。如果未安装 Antigravity 集成，跳过第一条命令。

```sh
labbaton antigravity remove
labbaton stop
# macOS 仅在启用过登录启动时执行
# labbaton autostart remove
python -m pip uninstall labbaton
```

卸载保留用户数据和远程任务。升级时先移除集成、停掉空闲服务，使用 `python -m pip install --upgrade .` 安装新版本，执行 `labbaton demo` 后再启动服务并重新启用需要的集成。

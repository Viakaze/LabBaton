# LabBaton

**可以直接让 AI 安装 LabBaton。** 把本页仓库链接和下面这段话发给本机 AI Agent，让它阅读 [AI_INSTALL.md](AI_INSTALL.md) 并按步骤安装。

> 请阅读这个仓库根目录的 AI_INSTALL.md，用独立虚拟环境安装 LabBaton 并跑通离线演示。保留我正在使用的服务和项目，先报告验证结果，暂不连接真实账号或服务器。

[English](README.md) · [安装与使用教程](docs/guide.zh-CN.md) · [给 AI 的安装指南](AI_INSTALL.md) · [MIT 许可证](LICENSE)

LabBaton 让一个主控智能体协调 Codex 和可选的远程 GPU 服务器。本机队列把研究任务、执行证据和验收决定保存在一起。换了对话，也能查到上次实验用了什么输入、结果由谁复核、为什么决定返工。

例如，比较两种算法时，主控可以先让 Codex 在两个独立工作区实现算法，再审核准备上传的文件和参数，提交远端实验，最后交给新线程独立复算。即使实验推翻了原假设，只要方法可靠、证据充分，也可以通过验收。

```mermaid
flowchart LR
  A["主控智能体 / MCP 或命令行"] --> B["LabBaton 本机队列"]
  B --> C["Codex 任务"]
  B --> D["可选的 SSH GPU 实验"]
  C --> E["报告与产物"]
  D --> E
  E --> F{"验收"}
  F -->|返工| B
  F -->|接受| G["研究决策和证据"]
```

## 一分钟体验

需要 **macOS 或 Linux，Python 3.10 及以上**。从仓库的 **Code → Download ZIP** 下载并解压，或克隆仓库。进入包含 `pyproject.toml` 的目录。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
labbaton demo
```

演示在一次性临时目录里提交同一个模拟任务两次，验证去重，要求原线程返工一次，最后验收。输出应包含 `"state": "accepted"`、`"turns": 2` 和 `"remote_calls": 0`。无需账号、模型、SSH 或 GPU。运行时只依赖 Python 标准库，安装时 pip 可能下载构建工具。

## 启动长期使用的队列

```sh
labbaton init
labbaton doctor
labbaton start
labbaton status
```

首次初始化会在 `~/.local/share/labbaton/` 下创建私有配置。默认使用**模拟执行器**。状态输出包含本地看板路径。要开展真实研究，请先[配置 Codex](docs/guide.zh-CN.md#codex)，选择自己账号可用的模型。

| 能力 | 工作方式 |
| --- | --- |
| 派单与返工 | 每轮明确验收条件、推理强度和依据。返工保留旧证据，按对应线程继续。 |
| 验收与依赖 | 工作完成后交给主控检查。只有验收通过，依赖它的任务才会开始。 |
| 远程计算 | 自行启用一个 SSH 目标，审核冻结清单后提交。可追踪总控 PID、回传小型结果，大型权重保留在服务器上。 |
| 跨会话恢复 | SQLite 记录任务、依赖、事件和研究决策。状态不明时先按原作业号核对，避免重复训练。 |

**个人设置与程序分开保存。** 模型、SSH 目标、主控规则、中文看板和通知都可以在仓库外的私有目录中配置。macOS 还支持按需开启登录启动和异常重启。详见[私有配置与登录启动](docs/guide.zh-CN.md#一个私有目录管理个人设置)。

## 让主控接手

本机安装了 Antigravity 时，可运行 `labbaton antigravity install` 注册 MCP 和 Skill。自动通知需要单独开启。其他支持 stdio MCP 的客户端可启动 `labbaton mcp`。后台调度服务需要保持运行。

> 使用 LabBaton 管理当前项目。先让 Codex 静态阅读评测代码，确认超时样本是否计入分母。允许用只读命令看源码，不运行被检查的脚本。先报告证据和局限，再提出 GPU 实验方案。

**使用边界**　只连接可信客户端和项目。主控可以派单、读取结果并作出验收决定。启用 SSH 后，实验脚本具有远端账号的权限，清单审核不能提供操作系统级隔离。配置、日志、数据和结果应留在私有环境。

- [完整安装、使用、排障与卸载](docs/guide.zh-CN.md)
- [English guide](docs/guide.md)
- [交给 AI 执行的安装指南](AI_INSTALL.md)
- [安全与隐私](SECURITY.md) · [参与贡献及测试](CONTRIBUTING.md)

LabBaton 为独立开源项目。真实集成取决于第三方工具的接口兼容性。项目采用 [MIT 许可证](LICENSE)。

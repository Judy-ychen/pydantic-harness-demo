# Pydantic Harness Demo

[English](README.md) · [离线检查](#离线检查) · [启动](#启动)

个人应用开发 Demo：Pydantic AI / Harness 驱动模型读写沙箱中的 Next.js 应用，AG-UI 展示对话与工具调用，Next.js Fast Refresh 更新预览。

![用户选择春日清晨的风格后，茶铺标题更新为 A sip of spring](docs/walkthrough.gif)

这段 20 秒的动图取自本地工作台，模型回复由脚本模拟。用户通过 `AskUser` 选择风格后，受限工具实际修改了 `TeaStore.jsx` 中的标题，浏览器通过 Next.js 热更新显示结果。本次演示没有调用真实模型或云沙箱。

## 工作台架构

![Starlette 通过 AG-UI 和 SSE 与浏览器通信，E2B 沙箱单独提供 Next.js 预览](docs/architecture.svg)

对话和应用预览走两条独立路径。浏览器把消息和选项发送给 Starlette，服务端通过 SSE 返回 AG-UI 事件。Agent 在沙箱里编辑代码，浏览器直接加载沙箱中的 Next.js 页面。SQLite 保存对话和执行记录，Git 保存应用源码版本。中断后可以查看记录，避免在结果不明确时自动重复写入。

仓库包含工作台、宿主程序、开发 Skill、Next.js 茶铺示例源码及离线检查。密钥、登录凭据、聊天记录和运行数据库均不随仓库分发。

## 启动

以下命令适用于 Linux 或 WSL。请准备 Python 3.12、Node.js 22、npm、Git、sh 和 tar。完整工作台需要你自己的 E2B 兼容沙箱配置。Pydantic AI 的 OpenAICodexProvider 会读取本机已有的 Codex 登录信息，请确认账号可使用 [server.py](server.py) 中配置的模型 `gpt-6.1-sol`。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix chat-ui ci --no-audit --no-fund
npm --prefix chat-ui run build
```

仅运行[离线检查](#离线检查)时，无需配置云沙箱和真实账号。要启动完整工作台，请先执行 `cp .env.example .env.local`。启动脚本会将该文件作为 shell 代码载入，请只使用自己信任的内容。

编辑 `.env.local`，填入控制台提供的 `E2B_API_URL`、`E2B_API_KEY` 和 `E2B_TEMPLATE_ID`。沙箱模板需要 Node.js 22、npm、Git、bash、tar、setsid、sha256sum、ripgrep 和支持 `--relative-to` 的 realpath；初始化需要 root 权限、useradd，以及 `/workspace` 和 `/data` 可写。宿主会创建受限开发用户，再运行 Agent 命令。如需网络代理，填写可选的 `SPIKE_PROXY_URL`。这些配置只供本机读取。

```sh
sh run.sh
```

打开 <http://127.0.0.1:7948/spike/workbench>。打开页面不会自动创建或恢复沙箱，点击工作台的连接按钮才会操作云端资源。首次连接会把 `next-app/` 的示例源码复制到新沙箱，再安装应用依赖并启动预览。

默认 Python 为 `.venv/bin/python`；可通过 `SPIKE_PYTHON` 指定已有环境。`SPIKE_E2B_ENV_FILE` 可指定其他私密配置文件，`SPIKE_STATE_DIR` 可指定独立运行数据目录。

## 当前能力与边界

- 代码浏览、真实文件修改、Next.js 实时预览、AskUser 追问与回答、执行中补充及停止。
- 本机 SQLite 保存对话和执行记录；重新打开页面可查看已经保存的消息。没有接入多用户权限、多实例 SSE 恢复或 Temporal。
- 单条消息可附 1 个附件：PNG/JPEG/WebP 最大 4,000,000 字节，UTF-8 文本或代码文件最大 256,000 字节。没有 PDF、Office、ZIP 解析。
- 视觉候选保存在本地 SQLite 中，可在同一工作台查看。新环境不包含历史截图或聊天记录。
- 支持手动暂停、恢复及超时暂停。按 Ctrl+C 退出工作台不会立即停止云端沙箱。
- 这是单人、本机工作台。默认只监听 `127.0.0.1`，没有平台登录鉴权，不要直接作为公网服务部署。云端运行会使用自己的沙箱资源。

## Git 保存

这个仓库的 `main` 保存工作台和内置应用源码。沙箱的自动 Git 同步默认关闭；当前源文件打包上传不需要启用它。

如果之后要测试自动保存，先在本机运行数据目录 `state-next/` 中创建 `git-sync-config.json`，设置 `enabled` 为 `true`、`remote` 为 `https://github.com/Judy-ychen/pydantic-harness-demo.git`、`branch` 为 `app-checkpoints`，并准备已登录且具有仓库写权限的 GitHub CLI。生成的应用源码只推到 `app-checkpoints`，与工作台 `main` 分开。换机或仓库访问者不要沿用仓库所有者的写入目标或凭据。

自动保存由宿主固定程序处理，模型不接触 GitHub 凭据。无变更不新增提交；推送失败不会被标成远端已保存。公开分支中的应用代码也会公开，启用前应确认生成内容适合公开。

## 离线检查

安装 Python 依赖并构建聊天前端后，在仓库根目录执行下列命令。[检查脚本](check_offline.py) 会在临时目录中提供占位登录文件，为每组检查创建独立运行目录。

```sh
.venv/bin/python check_offline.py
```

在 WSL Ubuntu、Python 3.12 和 Node.js 24.18 环境中，工作区、对话交互、视觉选项、进程重启、Git 同步五组离线检查均已通过。茶铺示例的开发环境指定 Node.js 22。检查使用模拟模型、模拟云 SDK 和临时本地仓库，不创建云沙箱、不调用真实模型、不推送 GitHub。详细范围见[英文检查表](README.md#run-the-checks)。

`requirements.txt` 和 `python-lock.txt` 沿用 Demo 已用版本：Pydantic AI 2.54.0、Harness 0.54.0、E2B 2.48.0。两个 Node 项目各自保留 `package-lock.json`。

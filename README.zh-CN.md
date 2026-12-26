# Pydantic Harness Demo

[English](README.md) · [离线检查](#离线检查) · [启动](#启动)

我做这个工作台，是想试试让用户在编程 Agent 改代码的过程中随时介入。你可以在 Next.js 预览里点选多个元素，让 Agent 先问清风格，执行中再补充要求，或直接停止并核对最后一次写入。

**Pydantic AI Harness** 提供 Agent 循环、Coder 工具和 AskUser。我把它们接入 E2B 工作区，负责将补充指令送到当前任务、管理后台作业、恢复未答问题，并通过 Git 检查点记录实际改动。

[跟着标题修改用例读代码](tests/check_interactions.py#L83) · [查看保存钩子](harness/checkpoints.py) · [查看离线检查](#离线检查)

![用户选择春日清晨的风格后，茶铺标题更新为 A sip of spring](docs/walkthrough.gif)

这段 20 秒的动图取自本地工作台，模型回复由脚本模拟。用户通过 `AskUser` 选择风格后，受限工具实际修改了 `TeaStore.jsx` 中的标题，浏览器通过 Next.js 热更新显示结果。动图中的工具只允许修改标题。仓库里的回归测试复用同一任务，由正式 Coder 的 `edit_file` 完成修改，再核对磁盘、Git 提交和工作台差异。两者都用脚本控制模型回复。

## 工作台架构

点击「点选批注」后可以连续选择多个元素，再点一次即可取消。点击「完成选择」或按 Esc 回到对话框，也可以直接点输入框。发送前可逐个移除引用，删掉 #2 后，#1 和 #3 保留原编号。发送时会附上剩余元素的编号、标签、文字、CSS 选择器和页面路径。运行 `node --test chat-ui/pageReferences.test.mjs` 可验证多选、删除和旧消息兼容性。

![Starlette 通过 AG-UI 和 SSE 与浏览器通信，E2B 沙箱单独提供 Next.js 预览](docs/architecture.svg)

[server.py](server.py) 创建单个[运行实例](harness/runtime.py)，把它交给 [Starlette 路由](workbench/routes.py)。要看 Harness 如何处理一次任务，可以顺着以下步骤读代码。

| 步骤 | 实现 |
| --- | --- |
| 接收输入 | [聊天前端](chat-ui/pageReferences.mjs) 用 `message.metadata.pageReferences` 传递批注。[服务端](harness/context.py) 校验编号和元素信息，再将选中的页面上下文交给模型。 |
| 询问用户 | [AskUser](harness/interaction.py) 按工具调用 ID 和题目标题匹配回答。风格可以单选，语言可以多选，多题一起提交。提交选项会保留你在输入框里写好的下一条消息。 |
| 调用工具 | [Agent 配置](harness/agent.py) 注册 Coder、Skills、AskUser 和执行钩子。[执行循环](harness/execution.py) 负责接收补充、停止任务和返回 AG-UI 事件。[沙箱](integrations/workspace.py) 单独运行 Next.js 预览。 |
| 保存版本 | [工具执行后的钩子](harness/checkpoints.py) 在写文件、改文件或执行命令后调用 Git。「版本与记录」标明触发保存的工具。每次快照可包含并行工具的多处修改，整轮差异按首尾两次提交计算。 |
| 恢复会话 | [恢复逻辑](harness/recovery.py) 从 SQLite 重建待回答的问题，分别核对对话结果和最终版本。进程中断后，如果无法确定某次写入是否成功，会保留记录供核对，避免自动重复执行。 |

[工作台状态](harness/events.py) 使用独立的 SSE 连接。首次打开或重连时获取快照，之后接收变更。[浏览器](workbench/assets/state.mjs) 每分钟再核对一次，以便找回遗漏的更新。聊天发送前只检查当前任务与待答状态，不重读历史附件。

仓库包含工作台、宿主程序、开发 Skill、Next.js 茶铺示例源码及离线检查。密钥、登录凭据、聊天记录和运行数据库均不随仓库分发。

## 启动

本机数据默认写入 `state-next/`。自定义时建议使用仓库外的专用目录，例如 `export SPIKE_STATE_DIR="$HOME/.local/share/pydantic-harness-demo"`。沙箱会接收 `next-app/` 和 `runtime/` 下的模板文件。工作台会拒绝将状态目录或视觉数据库放在这两处。服务启动时会为运行记录和差异等生成本地忽略规则。已经被 Git 跟踪的文件仍需单独核对。用 Windows Git 检出后在 WSL 里运行时，请保留配置文件的 LF 行尾。

以下命令适用于 Linux 或 WSL。请准备 Python 3.12、Node.js 22、npm、Git、sh 和 tar。完整工作台需要你自己的 E2B 兼容沙箱配置。Pydantic AI 的 OpenAICodexProvider 会读取本机已有的 Codex 登录信息，请确认账号可使用 [harness/runtime.py](harness/runtime.py) 中配置的模型 `gpt-6.1-sol`。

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

重连时会保留已有源码。旧沙箱如需更新批注，可把 [PreviewAnnotations.jsx](next-app/app/PreviewAnnotations.jsx)、[previewMarkers.mjs](next-app/app/previewMarkers.mjs) 和 [配套样式](next-app/app/PreviewAnnotations.module.css) 复制到应用的 `app/`，再参照 [layout.jsx](next-app/app/layout.jsx) 挂载该组件。刷新同一预览会保留草稿和编号，无法重新定位的批注需要移除或重新选择后再发送。

同一个列表里有多个同名按钮时，建议给每行设置稳定的 ID。例如[茶篮](next-app/components/TeaStore.jsx)用商品和规格标识一行。移除商品后，原来的批注会提示失效。发送前可以在对话框里删掉这条批注，或重新点选。

沙箱连接成功后，即使预览启动失败，也可以让 Agent 修复应用、保存源码，再刷新预览。文件列表仅缓存在内存中，服务重启后需重新连接。单个文件超过 500,000 字节仍会计入 Git 改动，工作台只显示文件名和改动类型。文本视图超过 1,000 个文件或 8,000,000 字节时，文件列表和对应的差异暂不可用。Git 保存和沙箱暂停仍可使用。若 Git 保存失败，或已启用的远端同步失败，工作台会阻止手动暂停。

默认 Python 为 `.venv/bin/python`，可通过 `SPIKE_PYTHON` 指定已有环境。`SPIKE_E2B_ENV_FILE` 可指定其他私密配置文件，`SPIKE_STATE_DIR` 可指定独立运行数据目录。

## 当前能力与边界

- 代码浏览、真实文件修改、Next.js 实时预览、AskUser 追问与回答、执行中补充及停止。
- 本机 SQLite 保存对话和执行记录；重新打开页面可查看已经保存的消息。没有接入多用户权限、多实例 SSE 恢复或 Temporal。
- 单条消息可附 1 个附件：PNG/JPEG/WebP 最大 4,000,000 字节，UTF-8 文本或代码文件最大 256,000 字节。没有 PDF、Office、ZIP 解析。
- 视觉候选保存在本地 SQLite 中，可在工作台或[独立视觉服务](visual_materials.py)查看。[TOS 上传和回读](integrations/storage.py)需要宿主另行提供存储适配器。
- 支持手动暂停、恢复及超时暂停。按 Ctrl+C 退出工作台不会立即停止云端沙箱。
- 这是单人、本机工作台。默认只监听 `127.0.0.1`，没有平台登录鉴权，不要直接作为公网服务部署。云端运行会使用自己的沙箱资源。

## 可选的视觉比较

安装 Python 依赖后，在仓库根目录的同一个终端执行以下命令。

```sh
.venv/bin/python visual_materials.py init --owner local-visual-demo-01
.venv/bin/python visual_materials.py serve
```

打开[比较页](http://127.0.0.1:7950/)查看三种视觉方向。独立页把选择保存在 SQLite 中。要继续当前任务，仍需回到原聊天回答。

<details>
<summary>关联原追问与可选存储</summary>

把 `--owner` 换为工作区 `sandbox.json` 中的 owner，并在 `init` 中同时传入 `--pending-json "$SPIKE_STATE_DIR/pending.json"` 和 `--tool-call-id "$CALL_ID"`。这里只接受一道单选题，三个选项分别以“东方雅致”“轻盈极简”“明快品牌”开头。请在当前终端导出同一个 `SPIKE_STATE_DIR`，或每次都用 `--db` 指定数据库。

宿主接入 TOS 时，请为 `upload_tos(db, set_id, storage=adapter)`、`Runtime(root, visual_storage=adapter)` 和 `visual_materials.server(db, storage=adapter)` 提供相同适配器。远端同步失败时，若回执包含 `local_saved: true`，表示本地已保留选择。上传过程中若选择发生变化，宿主会重新读取最新记录，自动补传一次。如果同步失败，请先核对最新选择，仅在没有新选择时原样重试。

</details>

## Git 保存

这个仓库的 `main` 保存工作台和内置应用源码。沙箱内的 Git 检查点和源码导出均可独立使用。[GitHub 同步](integrations/git_sync.py)默认关闭。

仓库所有者如需测试远端同步，可在本机运行数据目录 `state-next/` 中创建 `git-sync-config.json`，设置 `enabled` 为 `true`、`remote` 为 `https://github.com/Judy-ychen/pydantic-harness-demo.git`、`branch` 为 `app-checkpoints`，并准备已登录且具有仓库写权限的 GitHub CLI。生成的应用源码只推到 `app-checkpoints`，与工作台 `main` 分开。其他使用者请保留默认关闭的设置。

自动保存由宿主固定程序处理，模型不接触 GitHub 凭据。无变更不新增提交；推送失败不会被标成远端已保存。公开分支中的应用代码也会公开，启用前应确认生成内容适合公开。

导出前会检查当前提交及其可达历史，再用通过检查的版本重建源码和 Git 仓库。[路径规则](integrations/source_policy.py)同时用于创建检查点。历史中如有受限文件、链接或匹配已知凭据特征的内容，即使后来已经删除，导出也会被阻止。规则无法识别全部私密信息，分享前仍需核对。Git 传输包上限为 20 MB，最终压缩包上限为 50 MB。

补充消息和停止操作会核对任务 ID。补充发出后没收到确认，原样重试会复用消息 ID。重启后，工作台使用任务 ID 和消息 ID 核对 SQLite 中的记录。送达情况不明确时，请先核对回复和文件改动。回答交给模型前失败，原问题可以重答。交付后即使对话保存失败，原问题也会关闭。

点击停止后，工作台等已登记的后台作业退出再保存。等待用户回答期间点停止，也会重新核对最后的提交与差异。手动暂停会先清理作业再保存。遇到已暂停的沙箱，停止操作不会将它唤醒，最终保存标为未确认。停止过程中重启，尚未确认的清理任务会保留到重连。工作台按本轮首尾两次 Git 提交计算差异，缺少差异时显示改动数未知。

## 离线检查

安装 Python 依赖并构建聊天前端后，在仓库根目录执行下列命令。[检查脚本](check_offline.py) 会在临时目录中提供占位登录文件，为每组检查创建独立运行目录。

```sh
.venv/bin/python check_offline.py
```

[GitHub Actions 工作流](.github/workflows/offline.yml)与本地共用检查入口。**11 组离线检查**覆盖工作区、对话交互、页面上下文、任务生命周期、消息历史、视觉选项、进程重启、Git 同步、工作台事件、浏览器状态和聊天前端。检查使用模拟模型、模拟云 SDK 和临时本地 Git 仓库。真实模型效果、云沙箱可用性和 GitHub 推送需另行验证。详细范围见[英文检查表](README.md#run-the-checks)。

茶铺示例使用 Node.js 22 或更高版本。另行启动茶铺后，可用 `npm --prefix next-app run check` 检查首页和健康接口。草稿与计数器已移到独立的 `/fast-refresh` 页面，详见[示例说明](next-app/README.md)。

`requirements.txt` 和 `python-lock.txt` 沿用 Demo 已用版本：Pydantic AI 2.54.0、Harness 0.54.0、E2B 2.48.0。两个 Node 项目各自保留 `package-lock.json`。

# Pydantic Harness Demo

[中文说明](README.zh-CN.md) · [Run the checks](#run-the-checks) · [Start the workbench](#start-the-workbench) · [Architecture](#architecture)

What should a coding agent do when you ask it to “give the tea shop a new English headline”? I wanted to see what happens when it stops to ask about the tone, waits for a choice, then edits the page while I watch.

This single-user workbench pairs **Pydantic AI Harness** with an **E2B** workspace. The chat shows questions and tool calls alongside a live **Next.js** preview.

![The user chooses Spring morning. The agent edits TeaStore.jsx and the preview updates to A sip of spring.](docs/walkthrough.gif)

**About the 20-second walkthrough.** I used scripted model responses and a local workspace for this run. The question went through `AskUser`, a restricted tool edited the actual JSX file, and the browser showed the change through Fast Refresh. The animation uses selected frames with English labels. The full workbench uses the model and E2B setup below.

## Architecture

![A browser sends prompts and choices to Starlette. The agent streams events over SSE and edits files in E2B. Next.js serves the preview separately.](docs/architecture.svg)

| Step | What happens | Code |
| --- | --- | --- |
| Ask | The React chat sends a message to Starlette. AG-UI streams tool calls and responses over server-sent events. | [Chat](chat-ui/chat.jsx) · [Server](server.py) |
| Clarify | A deferred `AskUser` call leaves the question pending. The reply goes back to the matching tool call, so the user can make a choice before an edit. | [Interaction tests](check_interactions.py) |
| Edit | The Coder tools work inside the sandbox. Next.js serves the app directly to an iframe and refreshes it as files change. | [Workspace](workspace.py) · [Tea shop](next-app/components/TeaStore.jsx) |
| Review | SQLite stores conversation and execution history locally. Git checkpoints track app source in the workspace. Open the run history to inspect a diff. | [Workbench](workbench.html) · [Restart tests](check_worker_restart.py) |

I keep chat history and source history separate. After an interruption, the workbench can show what it recorded and leave an uncertain tool action for review. Automatically repeating a write could apply the same change twice.

## Run the checks

Use **Linux or WSL**, Python 3.12, Node.js 22 with npm, Git, `sh`, and `tar`. From the repository root, install the dependencies and build the chat UI.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix chat-ui ci --no-audit --no-fund
npm --prefix chat-ui run build
.venv/bin/python check_offline.py
```

The [runner](check_offline.py) creates temporary state directories and a placeholder login file for provider initialization. After installation, these checks require no model account, E2B key, or GitHub login.

**5 of 5 offline suites passed** on Ubuntu under WSL with Python 3.12 and Node.js 24.18. The sample app specifies Node.js 22 for development.

| Suite | What it checks |
| --- | --- |
| [Workspace](check_next.py) | Sandbox lifecycle with a simulated SDK, preview retries, real local Git checkpoints and source export |
| [Interactions](check_interactions.py) | AG-UI events, deferred questions, attachment limits, and conversation history |
| [Visual choices](check_visual.py) | Candidate previews, SQLite recovery, path validation, and rejection of cross-origin selections |
| [Worker restart](check_worker_restart.py) | Resuming a pending question and avoiding automatic replay after a forced shutdown |
| [Git sync](git_sync.py) | Local push receipts, retries, cancellation, and rejection of unsafe history |

The suites exercise deterministic scenarios. They do not measure model quality, live sandbox availability, or production reliability.

## Start the workbench

For a quick look at the [sample tea shop](next-app/) on its own, use Node.js 22 and run the following from the repository root.

```sh
npm --prefix next-app ci
NEXT_DEV_HOST=127.0.0.1 npm --prefix next-app run dev
```

Open [the sample app](http://127.0.0.1:3000). This mode runs only the storefront. Stop it with Ctrl+C.

### Full agent session

1. Complete the dependency and chat build steps above. The server uses `OpenAICodexProvider` with your local Codex login. Check that your account can use the model configured in [server.py](server.py), currently `gpt-6.1-sol`.
2. Copy [.env.example](.env.example) to `.env.local`. Set `E2B_API_URL`, `E2B_API_KEY`, and `E2B_TEMPLATE_ID` for your own sandbox. Keep credentials local. The launcher sources this file as shell code, so use a file you trust.
3. Run `sh run.sh` and open the [workbench](http://127.0.0.1:7948/spike/workbench). The interface is in Chinese. Select **连接火山沙箱** (Connect) to provision a sandbox or **恢复 / 重连沙箱** (Reconnect) to resume one. The first connection copies the example app, installs its dependencies, and starts Next.js.
4. Try *“Ask me which tone I want, then replace only the tea shop’s main headline in English.”* Open **版本与记录** (Run history) and select **查看改动** (View changes) to inspect the diff.
5. Use **暂停沙箱** (Pause) and verify the sandbox status before leaving. Stopping the local server does not immediately stop a cloud sandbox. Your provider may charge for running resources.

<details>
<summary>Sandbox template and local configuration</summary>

The template needs Node.js 22, npm, Git, Bash, `sh`, `tar`, `setsid`, `sha256sum`, ripgrep, and GNU `realpath`. Setup requires root access, `useradd`, and writable `/workspace` and `/data` directories. Commands run as a restricted development user after initialization.

Use `SPIKE_PYTHON` to choose a Python executable, `SPIKE_E2B_ENV_FILE` for another configuration file, `SPIKE_STATE_DIR` for a separate data directory, or `SPIKE_PROXY_URL` for an optional proxy.

</details>

### Scope and data

- Keep the workbench on loopback. It has no multi-user authentication or cross-instance stream recovery.
- Each message accepts a single PNG, JPEG, or WebP image up to 4,000,000 bytes, or one UTF-8 text/code file up to 256,000 bytes.
- Automatic GitHub sync is **off by default**. Local checkpoints work independently. The optional [sync module](git_sync.py) targets the owner's public `app-checkpoints` branch. Leave it disabled for your own experiments. Source exports include Git history, so inspect them before sharing.

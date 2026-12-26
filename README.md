# Pydantic Harness Demo

[中文说明](README.zh-CN.md) · [Run the checks](#run-the-checks) · [Start the workbench](#start-the-workbench) · [Architecture](#architecture)

I built this workbench to explore what happens when a user changes direction while a coding agent is editing an app. You can point to elements in a live Next.js preview, answer a question, send a correction mid-run, or stop and inspect the changes.

**Pydantic AI Harness** provides the agent loop, Coder tools and AskUser. I connected them to an E2B workspace and built the controls that route user input, stop background jobs, recover pending questions and save Git checkpoints.

**Follow one edit** · [Run the checks](#run-the-checks) · [Read the headline test](tests/check_interactions.py#L83) · [Inspect the save hook](harness/checkpoints.py)

![The user chooses Spring morning. The agent edits TeaStore.jsx and the preview updates to A sip of spring.](docs/walkthrough.gif)

The 20-second clip uses scripted replies, a local workspace and a tool limited to changing the headline. AskUser collects the choice, the tool edits the JSX file and Fast Refresh updates the browser. The offline test repeats the task with the standard Coder `edit_file` tool and verifies that the saved commit, file contents and displayed diff agree. The model decisions are scripted in both cases.

| What you can try | Where it happens | How to verify it |
| --- | --- | --- |
| Point to two products and remove one reference | [Preview picker](next-app/app/PreviewAnnotations.jsx) | [Product identity](tests/detail.test.mjs) · [Draft references](chat-ui/pageReferences.test.mjs) |
| Change direction while a job runs | [Run control](harness/execution.py) | [Follow-ups and retry handling](tests/check_interactions.py) |
| Answer a question after restarting | [Question recovery](harness/recovery.py) | [Restart checks](tests/check_worker_restart.py) |
| Stop a job and inspect its last write | [Sandbox](integrations/workspace.py) · [Git checkpoints](harness/checkpoints.py) | [Lifecycle checks](tests/check_lifecycle.py) |

## Architecture

![A browser sends prompts and choices to Starlette. The agent streams events over SSE and edits files in E2B. Next.js serves the preview separately.](docs/architecture.svg)

<details>
<summary>Trace the request, preview and answer payload</summary>

| Step | What happens | Code |
| --- | --- | --- |
| Ask | Starlette accepts one user turn. The harness supplies the saved history and tools, then streams the agent's actions and replies over AG-UI. | [HTTP routes](workbench/routes.py) · [Run loop](harness/execution.py) |
| Point | Click **点选批注** to select elements. The chat sends the remaining references in `message.metadata.pageReferences`. The server validates each number, tag, label, selector and page path before adding it to the model's input. | [Picker](next-app/app/PreviewAnnotations.jsx) · [Input validation](harness/context.py) |
| Clarify | A deferred `AskUser` call pauses the run. A reply identifies each question by tool call ID and header, so two cards can ask about the same topic. | [Chat](chat-ui/askUser.mjs) · [Answer validation](harness/interaction.py) |
| Edit | The Coder tools work inside the sandbox. Next.js serves the app directly to an iframe and refreshes it as files change. | [Workspace](integrations/workspace.py) · [Tea shop](next-app/components/TeaStore.jsx) |
| Review | SQLite records the conversation and execution history. Git tracks app source. Open the run history to inspect a diff. | [Workbench](workbench.html) · [Recovery](harness/recovery.py) |

Click a selected element again or remove its card in chat. Press **Esc** or **完成选择** to finish. Removing #2 leaves #1 and #3 intact, so instructions such as “align #1 with #3” keep their meaning. Run `node --test chat-ui/pageReferences.test.mjs` to check this behavior and compatibility with earlier messages.

Refreshing the same preview keeps the draft and its numbers. The picker checks the references against the new page. Remove or reselect any element it can no longer identify before sending.

For a question about style and another about languages, the chat sends both answers together. A draft in the composer stays available for the next message. The chat also sends `expectedPendingRunId` from the displayed question, or `null` for an ordinary message. If another tab changes the question, the server returns HTTP 409 and keeps the draft available.

```json
{"forwardedProps":{"expectedPendingRunId":"75b790b2-342d-4621-90a8-270e02c3c503","askUser":{"call-1":{"Style":["Minimal"],"Languages":["English","Chinese"]}}}}
```

</details>

### Following a run through the code

[server.py](server.py) creates a single [runtime](harness/runtime.py) and binds it to the workbench. [Agent setup](harness/agent.py) registers Coder, Skills, AskUser, step persistence and hooks. After `write_file`, `edit_file` or `shell`, an [after-tool hook](harness/checkpoints.py) asks the workspace to checkpoint the source. Git commits only when staged files change. **版本与记录** (Run history) identifies the tool that triggered each save. A checkpoint captures the workspace at that moment and can include edits from concurrent tools. View changes compares the first and last commits of the run.

Follow-ups and stop requests carry the displayed run ID. If a follow-up loses its acknowledgement, retrying the same draft reuses its message ID. On restart the workbench checks that ID against the saved messages for the run. If delivery is uncertain, check the reply and file changes before resending.

Stop waits for registered jobs to exit before taking the final Git checkpoint, including when the agent is waiting for an answer. Manual pause also stops those jobs before saving. If the sandbox is already paused, Stop leaves it paused and reports the final save as unconfirmed. A missing diff leaves the change count unknown.

A failure before the model receives an answer leaves the original question open for retry. Once the harness hands off the answer, it closes that question even if saving the conversation fails. On restart the harness rebuilds pending questions from SQLite and remembers any unfinished cleanup until the next sandbox connection.

The [workbench event stream](harness/events.py) sends a snapshot on connect and updates as the run changes. The [browser](workbench/assets/state.mjs) reconnects and checks the snapshot every minute to catch missed events. Before sending a message, chat checks the active task and pending questions without loading historical receipts or attachments. AG-UI carries the chat separately.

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

The [GitHub Actions workflow](.github/workflows/offline.yml) runs the same **11 offline suites** on pushes and pull requests. Look for `PASS: AskUser answer drives a real Coder edit` to find the headline check in the output.

<details>
<summary>Test coverage and environment</summary>

The development target for the sample app is Node.js 22. The offline checks also run on Ubuntu under WSL with Python 3.12 and Node.js 24.18.

| Suite | What it checks |
| --- | --- |
| [Workspace](tests/check_next.py) | Simulated sandbox lifecycle, preview retries, real local Git checkpoints and source export |
| [Interactions](tests/check_interactions.py) | Concurrent question cards, multiple selections, stale replies, attachments and conversation history |
| [Page context](tests/check_context.py) | Numbered references, field validation and model input |
| [Run lifecycle](tests/check_lifecycle.py) | Last writes during cancellation, receipt failures, question retries, file size boundaries and restart recovery |
| [Conversation history](tests/check_history.py) | Undelivered messages, identical retries and legacy receipts |
| [Visual choices](tests/check_visual.py) | Candidate previews, SQLite recovery, path validation and cross-origin rejection |
| [Worker restart](tests/check_worker_restart.py) | Forced shutdown during a save, pending questions and actions with an unknown outcome |
| [Git sync](tests/check_git_sync.py) | Local push receipts, retries, cancellation and history checks |
| [Workbench events](tests/check_events.py) | Initial snapshot, updates and reconnection |
| [Browser state](tests/check_events.mjs) | Slow snapshot responses and restoring a tab from the browser cache |
| [Chat](chat-ui/askUser.test.mjs) | Answer grouping, draft isolation, [task changes](chat-ui/task.test.mjs) and [page reference history](chat-ui/pageReferences.test.mjs) |

The suites exercise deterministic scenarios. They do not measure model quality, live sandbox availability, or production reliability.

</details>

## Start the workbench

For a quick look at the [sample tea shop](next-app/) on its own, use Node.js 22 and run the following from the repository root.

```sh
npm --prefix next-app ci
NEXT_DEV_HOST=127.0.0.1 npm --prefix next-app run dev
```

Open [the sample app](http://127.0.0.1:3000). With the server running, use `npm --prefix next-app run check` in a second terminal to verify the rendered headline, active filter, product card and basket. The [Fast Refresh example](http://127.0.0.1:3000/fast-refresh) is a separate page for testing draft and counter state. Stop the server with Ctrl+C.

### Full agent session

1. Complete the dependency and chat build steps above. The server uses `OpenAICodexProvider` with your local Codex login. Check that your account can use the model configured in [harness/runtime.py](harness/runtime.py), currently `gpt-6.1-sol`.
2. Copy [.env.example](.env.example) to `.env.local`. Set `E2B_API_URL`, `E2B_API_KEY`, and `E2B_TEMPLATE_ID` for your own sandbox. Keep credentials local. The launcher sources this file as shell code, so use a file you trust.
3. Run `sh run.sh` and open the [workbench](http://127.0.0.1:7948/spike/workbench). The interface is in Chinese. Select **连接火山沙箱** (Connect) to provision a sandbox or **恢复 / 重连沙箱** (Reconnect) to resume one. The first connection copies the example app, installs its dependencies, and starts Next.js.
4. Try *“Ask me which tone I want, then replace only the tea shop’s main headline in English.”* Open **版本与记录** (Run history) and select **查看改动** (View changes) to inspect the diff.
5. Use **暂停沙箱** (Pause) and verify the sandbox status before leaving. Stopping the local server does not immediately stop a cloud sandbox. Your provider may charge for running resources.

<details>
<summary>Sandbox template and local configuration</summary>

New workspaces include the picker. For an existing app, copy [PreviewAnnotations.jsx](next-app/app/PreviewAnnotations.jsx), [previewMarkers.mjs](next-app/app/previewMarkers.mjs) and [PreviewAnnotations.module.css](next-app/app/PreviewAnnotations.module.css) into its `app/` directory, then merge the import and component mount from [layout.jsx](next-app/app/layout.jsx). Reconnecting preserves existing source files.

Give repeated controls a stable parent ID, like the product and size ID in the [tea cart](next-app/components/TeaStore.jsx). Removing a row then invalidates its references. The chat asks you to remove or reselect them before sending.

If the app fails to start after connection, you can still ask the agent to repair it and save the source. Reconnect after a worker restart to refresh the in-memory file list. Files over 500,000 bytes still appear in the Git change list, with their contents omitted. A text view over 1,000 files or 8,000,000 bytes disables the file list and affected diffs. Git checkpoints and sandbox pause still work. A failed checkpoint or unconfirmed configured remote save blocks a manual pause.

The template needs Node.js 22, npm, Git, Bash, `sh`, `tar`, `setsid`, `sha256sum`, ripgrep, and GNU `realpath`. Setup requires root access, `useradd`, and writable `/workspace` and `/data` directories. Commands run as a restricted development user after initialization.

For local data, use a dedicated directory outside the checkout, for example `export SPIKE_STATE_DIR="$HOME/.local/share/pydantic-harness-demo"`. The default is `state-next/`. Keep state and visual databases outside `next-app/` and `runtime/`. Both directories supply files to the sandbox. The workbench creates local Git ignore rules for generated files, including receipts and diffs. Ignore rules do not untrack files already committed. Use the same environment when running the visual CLI. Keep shell configuration files in LF format when using WSL.

Use `SPIKE_PYTHON` to choose a Python executable, `SPIKE_E2B_ENV_FILE` for another configuration file, `SPIKE_STATE_DIR` for a separate data directory, or `SPIKE_PROXY_URL` for an optional proxy.

</details>

### Optional visual comparison

The [comparison server](visual_materials.py) stores three style samples and the selected answer in [SQLite](integrations/storage.py). After installing the Python dependencies, run both commands from the repository root in the same shell.

```sh
.venv/bin/python visual_materials.py init --owner local-visual-demo-01
.venv/bin/python visual_materials.py serve
```

Open [the comparison page](http://127.0.0.1:7950/). The standalone page records a preference locally. To continue an agent run, answer in the original chat.

<details>
<summary>Bind a pending question or supply remote storage</summary>

Use the workspace owner from `sandbox.json` and pass both `--pending-json "$SPIKE_STATE_DIR/pending.json"` and `--tool-call-id "$CALL_ID"` to `init`. This example expects one single-choice question with the three preset label prefixes 东方雅致, 轻盈极简 and 明快品牌. Set `SPIKE_STATE_DIR` in this shell or pass `--db` to each command. The launcher reads `.env.local` only for the process it starts.

The optional TOS adapter provides `scoped_key(path)`, async `put(key, data)` and async `get(key)` returning an object with a `data` attribute. Supply the same adapter to `upload_tos(db, set_id, storage=adapter)`, `Runtime(root, visual_storage=adapter)` and `visual_materials.server(db, storage=adapter)`. A failed remote sync can return HTTP 503 with `local_saved: true`. If a choice changes during upload, the host retries the upload once with the latest record. For a failed sync, retry the current choice only if no newer selection has been made.

</details>

### Scope and data

- Keep the workbench on loopback. It has no multi-user authentication or cross-instance stream recovery.
- Each message accepts a single PNG, JPEG, or WebP image up to 4,000,000 bytes, or one UTF-8 text/code file up to 256,000 bytes.
- Automatic GitHub sync is **off by default**. Local checkpoints work independently. The optional [sync module](integrations/git_sync.py) targets the owner's public `app-checkpoints` branch. Leave it disabled for your own experiments.
- Source export recreates the committed files and reachable Git history in a clean repository. It rejects unsupported paths, links and known credential patterns anywhere in that history, even if a file was later removed. The [path policy](integrations/source_policy.py) also applies to new checkpoints. The scan cannot identify every private value. Review the archive before sharing it. The Git bundle must fit within 20 MB and the final archive within 50 MB.

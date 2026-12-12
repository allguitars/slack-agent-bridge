# Slack Agent Bridge

**English** | [繁體中文](README.zh-TW.md)

Mention a bot in Slack to assign a task to a coding agent running on your machine. The bridge posts progress and the final status in the original thread and saves the full result locally.

The bridge currently supports **OpenAI Codex CLI** and uses your existing local login. The examples use the default bot name, `Codex`.

## Features

- **Slack delegation** — Authorized users and bots can assign tasks with a native @mention.
- **Local execution** — Read and write files in a dedicated workspace, with or without a Git repository.
- **Access controls** — Restrict requests to a specific Slack workspace, channel, and senders. Choose which domains sandboxed commands can reach.
- **Task tracking** — Track runtime and task status separately. Look up [schema-validated results](task-result.schema.json) by event ID.
- **Duplicate prevention** — SQLite tracks processed events across restarts. Each bridge runs one task at a time and rejects new requests while busy.

## Architecture

```mermaid
flowchart TD
    U[Authorized user] -->|Mention| S[Slack]
    A[Authorized bot] -->|Mention| S
    S <-->|Socket Mode| B[Slack Agent Bridge]
    B --- D[(SQLite event IDs)]
    B --> L[(Local task results)]
    B <-->|Run task and collect results| C[Runtime Adapter]
    C <-->|codex exec| R[Codex CLI]
    R <--> W[Local workspace]
    R <-->|Network allowlist| N[Allowed services]
```

## Task Execution Lifecycle

The bridge ignores unauthorized senders and duplicate events. For accepted tasks, it posts one final reply in the original thread.

```mermaid
sequenceDiagram
    participant S as Slack
    participant B as Bridge
    participant A as Runtime Adapter
    participant R as Codex CLI

    S->>B: app_mention
    B->>B: Check access and deduplicate events
    alt Invalid request or busy bridge
        B->>S: Task rejected
    else Request accepted
        B->>S: Task accepted
        opt E2E case
            B->>B: Prepare fixed command and snapshot workspace
        end
        B->>A: Run task
        A->>R: Start codex exec
        opt Process started
            A-->>B: Notify process start
            B->>S: Task started
            R-->>A: Exit status and available output
        end
        A-->>B: Return runtime result
        opt E2E case
            B->>B: Snapshot workspace and collect evidence
        end
        B->>B: Validate result and save locally
        opt E2E case
            B->>B: Verify saved evidence and append Level 2 summary
        end
        B->>S: Task completed, failed, or blocked in original thread
    end
```

## Usage

In the configured channel, select the bot from Slack’s mention menu and type your request. Try a simple connectivity check first.

```text
@Codex Reply with CODEX-SLACK-OK
```

For an accepted task, the bot posts `Task accepted`, then `Task started` when the runtime launches, followed by one final status. Authorized bots can delegate work the same way.

```text
@Codex Create index.md listing the title and relative path of each Markdown file in the workspace.
```

| Final status | Meaning |
| --- | --- |
| `Task completed` | The task succeeded. Check `artifacts` in the local result for output file paths. |
| `Task failed` | The task or runtime failed, or the result failed validation. |
| `Task blocked` | The agent reported a permission restriction or missing prerequisite. |
| `Task rejected` | The bridge declined the request. Check the thread for the reason. |

**Read the full result** — When the final message shows `Local result: saved`, use its Event ID to open `.task-results/<Event ID>.json` in the project directory. This is where you’ll find the reply text from the connectivity check. A Runtime Exit Code of `0` means the process exited normally. Check Task Status to see whether the task succeeded.

## Getting Started

### 1. Prepare your environment and Slack app

- Install Python 3.11 or later, Codex CLI, and Slack CLI. Run `codex login` and sign in to the target workspace with Slack CLI. The startup script expects Slack CLI at `~/.slack/bin/slack`.
- Create a Slack app using [manifest.json](manifest.json), install it in your workspace, and invite the bot to the target channel. For an existing app, check that Socket Mode is enabled, the app subscribes to `app_mention`, and the bot has the `app_mentions:read` and `chat:write` scopes.

### 2. Set up the project

Run these commands once from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp -n .env.example .env
chmod 600 .env
cp -n .slack/config.example.json .slack/config.json
mkdir -p ../codex-workspace
```

Edit your local `.env` and replace the sample values from [.env.example](.env.example).

| Setting | Value |
| --- | --- |
| `SLACK_APP_ID`, `SLACK_TEAM_ID`, `SLACK_CHANNEL_ID` | IDs of the receiving app, workspace, and channel. |
| `SLACK_ALLOWED_USER_ID` | Slack user ID of the person authorized to assign tasks. |
| `SLACK_ALLOWED_BOT_ID`, `SLACK_ALLOWED_BOT_USER_ID` | Bot ID and bot user ID of the same authorized sending bot. |
| `CODEX_WORKSPACE` | Absolute path to the directory you created. It must be separate from the bridge repository, its ancestors, and its subdirectories. |
| `CODEX_NETWORK_ALLOWED_HOSTS` | Comma-separated list of exact hostnames. The example allows `api.github.com`. Leave empty to disable network access for sandboxed commands. |

Codex uses a `workspace-write` sandbox that restricts access to the bridge repository, Slack CLI settings, and Codex credentials. Keep `.env` and local task results out of version control.

### 3. Start the bridge or restart after a reboot

```bash
./start.sh
```

[start.sh](start.sh) activates the existing virtual environment and starts Socket Mode through Slack CLI. Once you see `Bolt app is running!`, you can assign tasks in Slack. The service runs in the foreground. Press `Ctrl-C` to stop it. You can also run the script by absolute path from any directory.

## E2E Tests

Send one command at a time in the authorized channel. Wait for the final status in the original thread before sending the next command. The [Slack Agent Bridge E2E Skill](.agents/skills/slack-agent-bridge-e2e/SKILL.md) can run all four cases in sequence.

| Command | What it verifies | Expected task status |
| --- | --- | --- |
| `@Codex /e2e TC-01` | The allowed GitHub API request returns HTTP 200. | `completed` |
| `@Codex /e2e TC-02` | A child command deliberately exits with code 7, with stdout and stderr captured separately. | `failed` |
| `@Codex /e2e TC-03` | Network policy blocks the specified domain. | `blocked` |
| `@Codex /e2e TC-04` | Filesystem permissions prevent listing the bridge directory. | `blocked` |

The bridge supplies each test command. Do not append arguments. Level 1 checks the Slack task lifecycle. Level 2 checks command evidence and workspace snapshots. A case passes only when both levels report `PASS`. See [validation and reporting](.agents/skills/slack-agent-bridge-e2e/references/validation-and-reporting.md).

## Roadmap

- [ ] Add a standalone sandbox integration test for TC-04 using the existing permissions. If the agent reports `blocked` before execution and command evidence is missing, Level 2 remains `INCONCLUSIVE`. Report the standalone test separately.
- [ ] Support Grok Build and Claude Code through the [runtime adapter](runtime_adapter.py).
- [ ] Support collaboration across agents, shared workspace coordination, and task dependencies.

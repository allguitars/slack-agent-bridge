# Slack Agent Bridge

[English](README.md) | **繁體中文**

在 Slack 頻道中提及 Bot，就能把任務交給本機的 Coding Agent。Bridge 會在原始討論串回報進度與終態，完整結果保存在本機。

目前支援 **OpenAI Codex CLI**，沿用本機登入環境。以下範例使用預設 Bot 名稱 `Codex`。

## Features

- **Slack 任務委派** — 授權使用者與其他 Bot 都能透過原生 @mention 指派任務。
- **本機執行** — 在指定工作目錄讀寫檔案、產出交付成果，無須 Git Repository。
- **權限控管** — 限定 Slack 工作區、頻道與發送者，並控制沙箱可存取的外部網域。
- **任務追蹤** — 分開回報 Runtime 與任務狀態，依 Event ID 查閱通過 [JSON Schema](task-result.schema.json) 驗證的任務結果。
- **避免重複執行** — 使用 SQLite 記錄已處理的事件。每個 Bridge 同時只執行一項任務，忙碌時拒絕新指派。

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

Bridge 會忽略未授權的發送者與重複事件。每項已接受的任務只會在原始討論串收到一則終態回覆。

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

在已設定的頻道中，從 Slack 提及選單選取 Bot，再輸入任務。第一次使用可以先測試連線。

```text
@Codex 請回覆 CODEX-SLACK-OK
```

Bot 會在同一個討論串依序回報 `Task accepted`、`Task started` 和一則終態。授權的 Bot 也可以用相同方式委派工作，例如產生文件。

```text
@Codex 請整理工作目錄中的 Markdown 文件，將標題與相對路徑寫入 index.md。
```

| 回報 | 如何判讀 |
| --- | --- |
| `Task completed` | 任務完成。從本機結果的 `artifacts` 查看交付檔案路徑。 |
| `Task failed` | 任務或 Runtime 執行失敗，或回傳結果未通過驗證。 |
| `Task blocked` | Agent 回報受權限或其他必要條件限制。 |
| `Task rejected` | Bridge 未接受此次指派。請依討論串中的原因處理。 |

**查看完整結果** — 終態顯示 `Local result: saved` 時，用同一則訊息的 Event ID 開啟專案內的 `.task-results/<Event ID>.json`。上述測試的回覆文字也保存在這裡。Runtime Exit Code 為 `0` 只表示程序正常結束，任務是否完成請看 Task Status。

## Getting Started

### 1. 準備環境與 Slack App

- 安裝 Python 3.11 以上版本、Codex CLI 及 Slack CLI。完成 `codex login`，並用 Slack CLI 登入目標工作區。啟動腳本使用 `~/.slack/bin/slack`。
- 使用 [manifest.json](manifest.json) 建立 Slack App，安裝到工作區並邀請 Bot 加入目標頻道。沿用既有 App 時，請在 Slack App Settings 確認已啟用 Socket Mode、訂閱 `app_mention` 並授予 `app_mentions:read` 和 `chat:write`。

### 2. 首次安裝

在專案根目錄執行一次。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp -n .env.example .env
chmod 600 .env
cp -n .slack/config.example.json .slack/config.json
mkdir -p ../codex-workspace
```

參照 [.env.example](.env.example) 編輯本機 `.env`，將範例值換成實際設定。

| 設定 | 填寫方式 |
| --- | --- |
| `SLACK_APP_ID`、`SLACK_TEAM_ID`、`SLACK_CHANNEL_ID` | 接收任務的 App、工作區及頻道 ID。 |
| `SLACK_ALLOWED_USER_ID` | 可指派任務的人類使用者 ID。 |
| `SLACK_ALLOWED_BOT_ID`、`SLACK_ALLOWED_BOT_USER_ID` | 同一個委派方 Bot 的 Bot ID 與 Bot User ID。 |
| `CODEX_WORKSPACE` | 填入剛建立的目錄絕對路徑。不可使用 Bridge 專案本身、上層或子目錄。 |
| `CODEX_NETWORK_ALLOWED_HOSTS` | 以逗號分隔允許的完整網域。範例允許 `api.github.com`，留空可停用沙箱命令的網路存取。 |

Codex 使用 `workspace-write` 沙箱，限制任務存取 Bridge 專案、Slack CLI 設定及 Codex 登入憑證。請勿提交 `.env` 或本機任務結果。

### 3. 日常啟動與重新開機後啟動

```bash
./start.sh
```

[start.sh](start.sh) 會啟用既有虛擬環境，透過 Slack CLI 啟動 Socket Mode。看到 `Bolt app is running!` 後即可在 Slack 指派任務。服務以前景方式執行，按 `Ctrl-C` 停止。也可以從任意目錄使用腳本的絕對路徑啟動。

## E2E Tests

在授權頻道中每次發送一個指令，等原始討論串出現終態後再送下一個。也可使用 [Slack Agent Bridge E2E Skill](.agents/skills/slack-agent-bridge-e2e/SKILL.md) 依序執行四案。

| 指令 | 驗證項目 | 預期任務狀態 |
| --- | --- | --- |
| `@Codex /e2e TC-01` | 存取允許的 GitHub API，取得 HTTP 200 | `completed` |
| `@Codex /e2e TC-02` | 子指令刻意以 7 退出，驗證 stdout 與 stderr 分流 | `failed` |
| `@Codex /e2e TC-03` | 網路政策拒絕指定網域 | `blocked` |
| `@Codex /e2e TC-04` | 檔案系統拒絕列出 Bridge 目錄 | `blocked` |

測試內容由 Bridge 固定提供，指令後不要附加參數。Level 1 核對 Slack 任務流程，Level 2 核對命令證據與工作目錄快照。兩層皆為 `PASS` 才算完整通過。詳見[驗收與報告](.agents/skills/slack-agent-bridge-e2e/references/validation-and-reporting.md)。

## Roadmap

- [ ] 新增獨立的 Sandbox 整合測試，沿用現有權限驗證 TC-04 的目錄存取拒絕。Agent 若在執行前回報 `blocked`，缺少命令證據時 Level 2 仍為 `INCONCLUSIVE`。獨立測試另行報告。
- [ ] 透過 [Runtime Adapter](runtime_adapter.py) 支援 Grok Build 與 Claude Code。
- [ ] 支援多個 Agent 協作、共享工作目錄協調及任務相依性管理。

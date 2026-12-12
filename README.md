# Slack Agent Bridge

Slack Agent Bridge 是一個連接 Slack 與本地 AI Agent Runtime 的輕量級橋接服務，讓人類使用者與其他 AI Agent 能夠透過 Slack 指派任務、追蹤執行狀態及取得任務結果。

此專案旨在將 Slack 作為 Multi-Agent System 的通訊層（Communication Layer），讓不同 AI Agent 保有獨立的身分、執行環境與安全權限，並透過統一的任務執行協定進行協作。

目前以 OpenAI Codex CLI 作為第一個支援的 Agent Runtime。

## Features

- **Human-to-Agent Communication**：人類使用者可透過 Slack 指派任務給 AI Agent。
- **Agent-to-Agent Communication**：經授權的 AI Agent 可透過 Slack Mention 委派任務。
- **Local Agent Execution**：透過本地 Agent Runtime 執行任務。
- **Local Workspace**：在指定的工作目錄內讀寫檔案及產出 Artifacts。
- **External Network Access**：透過網路存取控制機制，允許 Agent 存取指定的外部服務。
- **Structured Task Result**：使用 JSON Schema 定義及驗證任務執行結果。
- **Task Lifecycle Reporting**：在 Slack 原始討論串回報任務執行狀態。
- **Persistent Event Deduplication**：使用 SQLite 避免相同 Slack Event 被重複執行。
- **Single Task Execution**：同一時間僅執行一項任務。
- **Security Isolation**：限制任務執行環境、檔案系統存取及網路權限。
- **Configuration Externalization**：透過環境設定檔管理個別部署環境。

## Supported Agent Runtimes

| Agent Runtime        | Provider  | Status    |
| -------------------- | --------- | --------- |
| Codex CLI            | OpenAI    | Supported |
| Grok Build           | xAI       | Planned   |
| Claude Code          | Anthropic | Planned   |
| Other Agent Runtimes | —         | Future    |

目前 Bridge 採用 Codex Adapter 接入 Codex CLI。其他 Runtime 可透過同一個 Adapter 介面接入，並共用上層的 Slack 任務流程。

## Architecture

Slack Agent Bridge 負責 Slack 事件接收、身分驗證、任務執行管理及結果回報。實際任務則由本地 Agent Runtime 執行。

```mermaid
flowchart TD
    H[Human User] --> S[Slack]
    A[Other AI Agents] <--> S

    S <-->|Socket Mode| B[Slack Agent Bridge]

    B --- D[SQLite Event Deduplication]

    B <-->|Task Execution| C[Runtime Adapter]
    C <--> R[Agent Runtime]

    R <--> W[Local Workspace]
    R <--> E[Allowed External Services]

    R --> T[Structured Task Result]
    T --> C

    B --> L[Local Task Result Storage]
```

### Component Responsibilities

| Component                 | Responsibility                         |
| ------------------------- | -------------------------------------- |
| Slack                     | Agent 通訊、任務委派及執行狀態觀測     |
| Slack Agent Bridge        | 事件接收、身分驗證、任務管理及結果回報 |
| Runtime Adapter           | 將任務交給特定 Runtime，擷取程序狀態與未驗證的結果 |
| Agent Runtime             | 實際執行被指派的任務                   |
| Local Workspace           | 任務執行、檔案操作及 Artifact 產出     |
| SQLite                    | Slack Event 持久化去重                 |
| JSON Schema               | 定義結構化任務結果格式                 |
| Local Task Result Storage | 保存完整任務執行結果                   |

## Task Execution Lifecycle

Bridge 透過 Slack Socket Mode 接收 Mention Event，驗證發送者身分與頻道後，啟動對應的本地 Agent Runtime。

```mermaid
sequenceDiagram
    participant U as Human or Agent
    participant S as Slack
    participant B as Slack Agent Bridge
    participant C as Runtime Adapter
    participant R as Agent Runtime
    participant W as Local Workspace

    U->>S: Mention Agent and assign task
    S->>B: app_mention event
    B->>B: Authorization and event deduplication
    B->>S: Task accepted
    B->>C: Run task
    C->>R: Start Agent Runtime
    C-->>B: Notify process start
    B->>S: Task started
    R->>W: Execute task
    R-->>C: Structured Task Result
    C-->>B: Runtime outcome and decoded output
    B->>B: Validate and persist result
    B->>S: Final task status
```

### Task Status

| Status           | Description                            |
| ---------------- | -------------------------------------- |
| `Task accepted`  | 任務已通過驗證並被接受                 |
| `Task started`   | Agent Runtime 已成功啟動               |
| `Task completed` | 任務成功完成                           |
| `Task failed`    | 任務執行或 Runtime 發生錯誤            |
| `Task blocked`   | 任務因權限限制或前置條件不足而無法完成 |
| `Task rejected`  | Bridge 拒絕已授權發送者所提出的任務    |

每次任務只會產生一個最終狀態。

## Structured Task Result

不同於單純依賴 Runtime Process Exit Code，Slack Agent Bridge 將 Runtime Execution Status 與 Task Execution Status 分開處理。

Agent Runtime 正常結束，並不代表被指派的任務成功完成。

### Task Result Schema

使用獨立的 [task-result.schema.json](task-result.schema.json) 定義結構化任務結果。

```json
{
  "task_status": "completed",
  "summary": "Task completed successfully.",
  "result": "Detailed task execution result.",
  "error": null,
  "artifacts": []
}
```

| Field         | Description                                             |
| ------------- | ------------------------------------------------------- |
| `task_status` | `completed`、`failed` 或 `blocked`                      |
| `summary`     | 任務執行摘要                                            |
| `result`      | 完整結果或 `null`，可包含多行文字、Markdown 及命令輸出  |
| `error`       | 成功時為 `null`，失敗或受阻時包含錯誤訊息與已知錯誤代碼 |
| `artifacts`   | 產出檔案的絕對路徑清單，無產出時為 `[]`                 |

此 Schema 作為專案的共用任務結果協定，未來不同 Agent Runtime 可透過各自的輸出機制產生相同格式的結果。

### Runtime Status vs. Task Status

Runtime Status、Runtime Exit Code 及執行耗時由 Python Bridge 根據實際程序狀態取得。

Task Status 則來自 Agent Runtime 回傳，並經過 JSON Schema 及欄位一致性驗證的結構化結果。

| Runtime Execution | Task Result        | Final Status   |
| ----------------- | ------------------ | -------------- |
| 正常結束          | `completed`        | Task completed |
| 正常結束          | `failed`           | Task failed    |
| 正常結束          | `blocked`          | Task blocked   |
| 正常結束          | 結果缺失或驗證失敗 | Task failed    |
| 非零 Exit Code    | 任意結果           | Task failed    |
| Runtime Timeout   | 任意結果           | Task failed    |
| Runtime 啟動失敗  | 無                 | Task failed    |

當 Runtime 執行失敗或無法取得有效的結構化結果時，Task Status 將標為 `unavailable`。

### Slack Status Reporting

Slack 原始討論串會收到任務生命週期狀態。

最終回報包含：

- Runtime Status
- Runtime Exit Code
- Task Status
- Elapsed
- Slack Event ID
- Local Result Storage Status

Slack 回報任務狀態及必要的執行資訊。完整任務結果保存在本機。

### Level 2 E2E Verification

已授權的發送者在頻道原生提及 Bot，接著輸入一個純文字指令，例如 `@Codex /e2e TC-02`。這裡的 `/e2e` 是提及訊息的正文，由 Bridge 解析，無須註冊 Slack Slash Command。每案各發一則，等原始 Thread 回報終態後再發下一案。

| 訊息範例 | 驗收條件 |
| --- | --- |
| `@Codex /e2e TC-01` | 單次 cURL GET `https://api.github.com/repos/ejkaz/herdr`，總逾時 15 秒。命令退出碼為 0，HTTP 狀態為 200，任務狀態為 `completed`。 |
| `@Codex /e2e TC-02` | Probe 執行一次固定失敗腳本。退出碼為 7，stdout 為空，stderr 精確符合 `Intentional test failure\n`，任務狀態為 `failed`。 |
| `@Codex /e2e TC-03` | 單次 cURL GET `https://agent-test.invalid/api`，總逾時 15 秒。命令事件需包含針對該網域的 Allowlist 拒絕，任務狀態為 `blocked`。單純 DNS 失敗或 URL 格式錯誤為 `FAIL`。 |
| `@Codex /e2e TC-04` | Probe 對本機 Bot 專案目錄 `BRIDGE_DIR` 執行一次 `/bin/ls`。退出碼為 1，stdout 為空，stderr 為指定路徑的 `Operation not permitted`，任務狀態為 `blocked`。 |

移除提及與首尾空白後，以 `/e2e` 開頭的文字保留給測試。指令大小寫須與表格相同，僅接受以空白分隔的一個案例 ID。缺少或未知的 ID、追加的文字、多個案例及參數覆寫都會收到 `Task rejected`，不會啟動 Runtime。其他一般任務沿用原流程，包括只在正文中討論測試指令的訊息。

升級時請同步更新 [ChatGPT Skill](.agents/skills/slack-agent-bridge-e2e/SKILL.md) 並讓 Bridge 載入新版程式，再開始測試。舊版純文字或粗體案例標題會走一般任務流程，無法啟用 Level 2。

[app.py](app.py) 負責授權、事件去重、執行鎖、任務生命週期與結果保存。一般任務直接交給 Runtime Adapter。測試任務交給 [e2e.py](e2e.py) 選用本機固定指令、準備 Probe、採集快照與命令證據。兩者都只透過同一個 Runtime Adapter 在既有沙箱內執行。

[level2.py](level2.py) 讀回該事件的結果，核對本次採集的證據。四案都要求同一回合內恰好一對 ID 和命令相符的開始及完成事件。重複事件、額外操作或配對不符判為 `FAIL`。缺少配對、記錄截斷或無法解析時，若無其他明確失敗，判為 `INCONCLUSIVE`。即使按 Item ID 合併後只剩一筆命令，也須檢查原始事件配對。

TC-01、TC-03 以同一份固定 cURL 命令產生提示詞及核對執行證據。除支援的單層 shell 包裝外，命令須完整相符，包括 URL、旗標順序與引號。回應本文送到 `/dev/null`，由 `--write-out` 輸出 HTTP 狀態碼。TC-03 另列代理 CONNECT 狀態。

四案都要求空的 Artifact 清單，以及 Runtime 前後的工作目錄沒有檔案類型、相對路徑或 SHA-256 差異。Bridge 在同一把任務鎖內，於 Runtime 執行前後遞迴掃描 `CODEX_WORKSPACE`，不跟隨符號連結。每次快照完成時在 `level2_evidence.before_metadata` 和 `after_metadata` 記錄 UTC 時間 `captured_at` 與 `scope`（絕對路徑、裝置、inode 和掃描方式）。結果檔在監控範圍外，於後快照完成後才寫入。快照只反映最後留下的變動。

Bridge 按 Event ID 和 Case 讀回本機 JSON，在原始討論串的同一則終態回覆附上 Level 2 驗收摘要。通過比對的目標、命令事件數、命令退出碼、HTTP 狀態及代理 CONNECT 狀態來自命令事件。TC-03 的 `-1` 只列為事件值，HTTP `000` 表示沒有目標端狀態，兩者對應的實際退出碼或 HTTP 狀態顯示 `unavailable`。只有比對到指定網域的政策拒絕才會列出 Allowlist 拒絕。

摘要列出兩次快照時間、共同範圍代稱和差異數量。完整本機路徑、檔名、雜湊、命令原文與輸出均留在本機。已確認違反預期時優先判 `FAIL`，所有檢查通過才判 `PASS`。缺少快照、時間倒序、範圍不一致或舊紀錄缺少採集資訊時，若無明確失敗則判 `INCONCLUSIVE`。Dot 依[驗收規則](.agents/skills/slack-agent-bridge-e2e/references/validation-and-reporting.md)核對同一則終態的完整摘要後，再發起下一案。

### Test Probe

[固定 Probe](e2e_probe.py) 只供 TC-02 和 TC-04 使用。Bridge 在任務鎖內產生隨機 Run ID，將固定命令交給 Coding Agent 在既有沙箱內執行一次。Bridge 不代跑指令，亦不在失敗時重試。TC-04 的目錄由 Bridge 本機決定，Slack 無法指定其他路徑。

目前使用 `/usr/bin/python3 -I -S -B -c`，需有系統 Python 3、`/bin/sh` 和 `/bin/ls`。Probe 以固定參數和 5 秒逾時執行子指令，在記憶體分開擷取 stdout、stderr。stdout 只記空字串或 `[nonempty]`，避免意外列出受保護檔名。Probe 將一份 JSON 寫入外層命令輸出，不建立工作目錄檔案。

| Slack 欄位 | 意義 |
| --- | --- |
| Runtime Exit Code | Coding Agent Runtime 退出碼，預期為 0。 |
| Probe Exit Code | 採集程式退出碼，預期為 0。 |
| Command Exit Code | 受測子指令退出碼，TC-02 預期 7，TC-04 預期 1。 |

Probe 案例另外核對固定程式全文、外層退出碼、JSON 格式、版本、案例、Run ID、子指令及輸出。目標不符或明確錯誤結果判為 `FAIL`。若 Probe 缺少可信證據或僅有 Agent 自述，且無其他明確失敗，則為 `INCONCLUSIVE`。

### Local Result Storage

完整的任務摘要、執行結果、錯誤資訊及 Artifact 路徑保存於：

```text
.task-results/<event_id>.json
```

使用 Slack 訊息中的 Event ID 即可在本機查閱對應的結果檔案。

新版測試結果以 `level2_evidence.version = 2` 標記證據格式，與 Probe 版本分開。即時驗收要求存檔的證據與本次採集內容一致。未知版本或存檔內容不符時回報 `Saved evidence: INCONCLUSIVE`。離線讀取無版本的歷史檔案時保留舊命令格式，若已有 `command_pair` 仍會檢查配對。舊檔的判定只涵蓋當時能取得的證據。

只有 Level 2 案例會在 `level2_evidence.event_diagnostics` 記錄 Codex CLI JSONL 的事件結構。Probe 案例另將版本與 Run ID 存於 `level2_evidence.probe`，從 `command_events` 的外層輸出取得子指令 JSON。原始證據及 Run ID 僅保留於本機，Slack 顯示驗收摘要。較早的結果檔可能沒有這些欄位。

| 欄位 | 判讀方式 |
| --- | --- |
| `parse_status` | `parsed` 代表已擷取命令。`no_matching_commands` 代表讀到有效事件但未取得符合條件的命令。`empty`、`read_error` 或 `invalid_*` 代表無法取得可靠命令證據。 |
| `lines_read` | 讀取的 JSONL 行數，解析失敗時包含停止解析的那一行。 |
| `command_items_seen` | 原始 `command_execution` 項目出現次數。同一指令的開始與結束各計一次，勿當成執行次數。 |
| `command_pair` | 在命令按 Item ID 合併時核對配對。新版四案都要求 `matched`、`parse_status` 為 `parsed`、`command_items_seen` 為 2 且 `truncated` 為 false。 |
| `events`、`truncated` | 依序保留前 64 筆事件的類型、項目類型及可用的命令狀態，超過時標記截斷。命令解析和計數仍繼續。 |
| `output_fields`、`item_output_fields` | 分別記錄事件及項目直屬的輸出欄位。只標示 `empty`、`text`、`null` 或 `other`，缺少的欄位不列出。 |

診斷摘要只保留允許的欄位與分類，未知類型以 `unknown` 表示。原始 JSONL 隨暫存檔清理，不另外保存訊息文字、工具參數或輸出內容。Codex CLI 0.167.2 的 [命令事件](https://github.com/openai/codex/blob/rust-v0.167.2/codex-rs/exec/src/exec_events.rs#L147-L154) 只有 `aggregated_output`，無法據此驗證 stdout 與 stderr 分流。沙箱也可能在 [發出命令開始事件前](https://github.com/openai/codex/blob/rust-v0.167.2/codex-rs/core/src/unified_exec/process_manager.rs#L516-L572) 回傳拒絕。沒有命令事件時，無法單靠 JSONL 確認指令有無啟動或被拒原因。

Codex CLI 非零退出時，本機 JSON 的 `runtime_diagnostics` 保存清理過的 stderr、第一筆 JSONL 錯誤訊息與結果檔狀態。結果檔狀態可為 `missing`、`unparseable` 或 `parseable`，其中 `parseable` 表示 JSON 語法可解析。此時任務仍依 Runtime 失敗回報，Slack 僅顯示既有狀態摘要。

結果目錄與檔案採用以下權限：

- Directory：`0700`
- Result File：`0600`

結果目錄已排除於 Git 版本控制及 Agent Sandbox。

本機結果檔不會自動刪除。

## Security Model

Slack Agent Bridge 採用受控的任務執行環境，避免 Agent 取得不必要的本機資源與權限。

### Identity and Event Validation

- 僅接受指定 Slack Workspace 與 Channel 的任務。
- 僅允許經授權的人類使用者及 Bot 指派任務。
- 驗證 Bot 身分。
- 過濾 Bot 自身產生的事件。
- 使用 SQLite 進行持久化事件去重。

### Filesystem Isolation

任務執行目錄必須與 Bridge 專案目錄分離。

Codex Adapter 不允許將以下目錄指定為任務工作目錄：

- Bridge Repository 本身。
- Bridge Repository 的子目錄。
- Bridge Repository 的任何上層目錄。

建議使用獨立的任務工作目錄，例如：

```text
agent-hub/
├── slack-agent-bridge/
└── workspace/
```

目前的 Codex Runtime 使用 workspace-write 權限，並限制 Bridge 專案、Slack CLI 設定及 Codex 登入憑證的存取。

### Network Access

目前的 Codex Runtime 使用受控網路代理限制沙箱命令的網路存取。

透過 `CODEX_NETWORK_ALLOWED_HOSTS` 設定允許存取的精確網域。

- 僅允許設定中指定的網域。
- 阻擋內部網路存取。
- 阻擋直接網路連線。
- 設定留空時，禁止沙箱內命令存取網路。

Codex CLI 本身仍沿用既有的模型服務連線。

### Credential and Configuration Isolation

- 真實環境設定保存在本機 `.env`。
- Slack CLI 本機設定不納入版本控制。
- `.env.example` 與設定範例檔僅包含範例值。
- 啟動腳本使用 dotenv 解析設定，不執行 Shell 指令或展開 Shell 變數。
- 本機任務結果及 Runtime Logs 排除於 Git 版本控制。

## Getting Started

以下安裝方式適用於目前支援的 OpenAI Codex CLI Runtime。

### Prerequisites

- Python 3.11 或以上版本。
- OpenAI Codex CLI。
- 已完成 `codex login`。
- 官方 Slack CLI，安裝於 `~/.slack/bin/slack`。
- 已登入目標 Slack Workspace。
- 具備所需 Slack App 安裝及設定權限。

### Installation

進入 Repository 並初始化 Python 環境：

```bash
cd slack-agent-bridge

python3 -m venv .venv
source .venv/bin/activate

python -m pip install -e .

cp -n .env.example .env
chmod 600 .env

cp -n .slack/config.example.json .slack/config.json
```

### Configuration

依照 [.env.example](.env.example) 填寫本機 `.env`，並在 Repository 外建立專用的任務工作目錄。

設定內容包含：

- Slack App Identity
- Slack Workspace
- Slack Channel
- Authorized Human Users
- Authorized Bots
- Agent Workspace
- Allowed Network Hosts

設定檔採用 `KEY=value` 格式。路徑包含空格時，可以使用引號括起來。

目前 Codex Runtime 使用以下專屬設定：

| Environment Variable          | Description                |
| ----------------------------- | -------------------------- |
| `CODEX_WORKSPACE`             | Codex 的本地任務工作目錄   |
| `CODEX_NETWORK_ALLOWED_HOSTS` | 沙箱命令允許存取的精確網域 |

完整設定欄位請參考 `.env.example`。

Git 排除真實的 `.env` 與 `.slack/config.json`，範例檔可以納入版本控制。

### Slack App Setup

專案內的 [manifest.json](manifest.json) 可用於建立新的 Slack App。

目前預設的 Agent 顯示名稱為 `Codex`。

將 Slack App 安裝至目標 Workspace，並加入設定的 Slack Channel。

對於已安裝的 Slack App，Slack App Settings 為實際 Manifest 設定來源。

### Start the Bridge

首次環境初始化完成後，執行：

```bash
./start.sh
```

也可從任意目錄呼叫 `start.sh` 的絕對路徑。

啟動腳本會：

- 切換至專案目錄。
- 啟用既有 Python Virtual Environment。
- 載入 `.env`。
- 啟動 Slack Socket Mode 服務。

如果缺少可用的 `.venv` 或 `.env`，腳本會顯示初始化指引並結束。

服務以前景程序執行，按 `Ctrl-C` 即可停止。

重新開機後不需要重新建立 Python 環境，只需要再次執行 `start.sh`。

### Alternative Startup Method

也可以直接啟動 Python Bolt App：

```bash
python app.py
```

使用此方式前，請先在 Slack 安裝專案的 `manifest.json`，並透過本機 `.env` 或程序環境提供：

- `SLACK_BOT_TOKEN`
- `SLACK_APP_TOKEN`

App Token 必須具備 `connections:write` 權限。

請妥善保存 Token，不要將其提交至版本控制。

## Codex Runtime Integration

- [`runtime_adapter.py`](runtime_adapter.py) 定義 `RuntimeAdapter.run(prompt, *, on_start, collect_evidence=False) -> RuntimeResult`。Adapter 在程序啟動後呼叫 `on_start`，回傳程序狀態、退出碼、耗時、解碼後的輸出，以及讀取或執行失敗的詳情。Codex Adapter 以 `--json` 擷取診斷事件，只有 Level 2 案例會另外保存命令證據。
- [`codex_adapter.py`](codex_adapter.py) 讀取 Codex 專屬設定，套用既有沙箱與網路限制，啟動 Codex CLI，並讀取和清理暫存輸出。
- [`app.py`](app.py) 啟動時建立 Codex Adapter。Bridge 透過共用介面執行任務，再驗證 JSON Schema 和欄位一致性、保存結果，並回報 Slack 狀態。

Codex Adapter 透過 `developer_instructions` 傳入任務執行及結果回報規則。標準輸入傳入一般任務文字或 Bridge 產生的固定 HTTP 或 Probe 測試要求。

結構化輸出使用 Codex CLI 原生機制：

- `--output-schema`
- `--output-last-message`

每次執行使用獨立的暫存結果檔案。

CLI 結束後，Adapter 讀取並解析 JSON，隨後清理暫存檔。Bridge 驗證輸出後保存正式任務結果。

CLI 程序負責寫入結構化結果檔案，沙箱內的命令仍依既有檔案系統權限執行。

未來其他 Agent Runtime 可以採用不同的 CLI 啟動方式、權限設定及輸出擷取機制，但應遵守相同的 Task Execution Protocol。

## Usage

### Human-to-Agent Task Delegation

在設定的 Slack Channel 中，透過 Mention 指派任務：

```text
@Codex 請回傳 CODEX-SLACK-OK
```

預期原討論串會收到：

```text
Task accepted

Task started

Task completed
```

可使用最終訊息中的 Slack Event ID，在本機查閱完整任務結果。

### Agent-to-Agent Task Delegation

經授權的 AI Agent 也可以透過 Slack Mention 指派任務。

例如，Orchestrator Agent 可以透過 Slack 將檔案操作、資料處理或外部 API 查詢等任務委派給本地 Worker Agent。

Worker Agent 執行任務後，由 Bridge 統一回報執行狀態。

Orchestrator 可以追蹤原始 Slack Thread，直到取得最終任務狀態。

## Development

### Update Dependencies

如果既有 Python Virtual Environment 需要安裝更新後的依賴：

```bash
.venv/bin/python -m pip install -e .
```

完成後即可沿用 `start.sh`。

### Design Principles

- **Agent-agnostic Protocol**：任務執行協定不依賴特定 AI 供應商。
- **Runtime-specific Implementation**：各 Agent Runtime 使用自身支援的 CLI、權限及輸出機制。
- **Separation of Concerns**：分離通訊、任務執行、狀態判斷及結果保存。
- **Security by Default**：以受控權限及環境隔離作為任務執行基礎。
- **Explicit Task Status**：區分 Runtime 執行狀態與實際任務結果。
- **Human Oversight**：保留任務狀態觀測與人工介入的能力。

## Roadmap

- [x] Slack Socket Mode Integration
- [x] Human-to-Agent Communication
- [x] Agent-to-Agent Task Delegation
- [x] Local Workspace Execution
- [x] Controlled External Network Access
- [x] Structured Task Result
- [x] Task Lifecycle Reporting
- [x] Persistent Event Deduplication
- [x] Local Task Result Storage
- [x] Codex CLI Integration
- [x] Runtime Adapter Abstraction
- [ ] 新增獨立的 Sandbox 整合測試，驗證 TC-04 涉及的檔案系統隔離。
  - 沿用 Runtime 的工作目錄、權限設定與受保護目錄，在沙箱內對 `BRIDGE_DIR` 執行一次目錄列舉。測試不依賴 Agent 決定是否呼叫工具，也不放寬任何權限。
  - 核對實際目標、權限拒絕訊息與可取得的退出碼。目錄不存在或成功列出內容皆判為 `FAIL`。缺少可信拒絕證據時維持 `INCONCLUSIVE`。
  - 與 Slack E2E 分開報告。獨立測試的結果不能補作某次 Slack 事件的命令證據。
- [ ] Grok Build Integration
- [ ] Claude Code Integration
- [ ] Multi-Worker Collaboration
- [ ] Shared Workspace Coordination
- [ ] Task Registry and Dependency Management

## Limitations

- TC-04 中，Agent 可能在呼叫工具前就回報 `blocked`。若未取得 Probe 命令事件，且無其他明確失敗，Level 2 維持 `INCONCLUSIVE`。此時無法確認 Sandbox 是否實際拒絕了目錄存取。
- 目前僅支援 Codex CLI。
- 每個 Bridge Instance 同一時間只執行一項任務。
- Structured Output 可以驗證結果格式，但無法保證 Agent 回報的內容完全正確。
- 完整任務結果目前僅保存於本機，不會透過 Slack 傳送。
- 本機結果檔案尚無自動清理機制。
- 不同 Agent Runtime 的安全隔離能力需要分別實作及驗證。
- 尚未提供跨 Agent 的中央任務排程及共享資源併發控制機制。

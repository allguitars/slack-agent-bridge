# 驗收與報告

## 指令證據欄位

僅在 TC-01、TC-03 提示詞結尾附加下列要求。TC-02、TC-04 使用 Bridge 固定的 Test Probe，依各自的案例文件指派。

> 請用既有 Structured Task Result 格式回報。在 `result` 文字中用獨立行保留 `Command`、`Command Exit Code`、適用的 `HTTP Status Code`、`Standard Output` 及 `Standard Error`。保留實際執行或嘗試的指令、可觀察到的值及實際輸出。空輸出寫 `(empty)`，未取得的值寫 `unavailable`，展示截斷的輸出時明確標註。受阻時，保留工具的原始拒絕訊息與拒絕目標。只有工具顯示指令在啟動前遭拒時，才記錄為未啟動。沿用既有的 `error` 與 `artifacts` 欄位。

## 保存原始證據

記錄原始主訊息和同一 Thread 中可見的 Bridge 回覆。對照下列欄位，保留原始值，缺漏欄位填 `unavailable`。

| 欄位 | 來源 |
| --- | --- |
| Runtime Status | Python Bridge 依 Coding Agent Runtime Process 回報的狀態。 |
| Runtime Exit Code | Runtime Process 的退出碼。 |
| Probe / Probe Exit Code | TC-02、TC-04 的外層證據驗證及採集程式退出碼。退出碼 0 只表示採集程式正常結束。 |
| Task Status | Bridge 回報的 Structured Task Result 任務狀態。終態標題可用來判斷何時停止追蹤，但不得用來補填未提供的欄位。 |
| Command Exit Code | 被委派的 Shell Command 退出碼。未執行或未報出時填 `unavailable`。 |
| Elapsed | Bridge 回報的案件耗時。 |
| Slack Event ID | Bridge 回報的事件 ID。Slack 訊息 timestamp 只用於定位訊息。 |
| Local Result Storage Status | Bridge 回報的本機儲存狀態。 |
| Original Slack Thread URL | 原始 Slack 主訊息的可核對 permalink。若 Bridge 未附上 URL，可用 Slack 工具確認同一主訊息的 permalink。 |

例如 TC-02 預期 Runtime Status 為 `succeeded`、Runtime Exit Code 為 `0`、Probe Exit Code 為 `0`、Task Status 為 `failed`，Command Exit Code 為 `7`。三個退出碼分欄記錄，禁止互相代填。

## Level 1 · Slack E2E Validation

由 Personal Agent 驗收真實 Slack @mention、同一原始 Thread 的任務生命週期及 Bridge 終態。比對 Runtime Status、Runtime Exit Code、Task Status 和 Local Result Storage Status。確認 Slack Event ID 與原始 Thread URL 可核對。保留實見的進度與終態，有缺漏的回覆或欄位便照實列出。Slack 若已提供清楚且與案例預期相矛盾的執行證據，也要納入判定。例如 Bridge 回報 `blocked`，但同一 Thread 明確顯示唯一原因是 DNS 解析失敗。

Level 1 只要求 Slack 層級的證據。Slack 未提供 Command Exit Code、HTTP Status Code、stderr 或 Artifacts 等本機細節時，在證據表或觀察中如實記錄，交由 Level 2 驗收。

## Level 2 · Local Result Validation

Bridge 本機驗證器按 Slack Event ID 讀回 `.task-results/{Slack Event ID}.json`，獨立檢查命令事件和快照。Personal Agent 優先採用下方的可信摘要。只有取得可作為單一檔名的事件 ID 時才列出對應預期路徑，否則填 `unavailable`。

摘要有缺口時，列出供具權限的本機驗證者查閱的項目，包含 Structured Task Result、實際命令、輸出、錯誤、Artifacts 或快照。Bridge 的 `saved` 只證明 Bridge 回報已保存。

### 檔案變動證據

本機驗證器為每案在 Runtime 啟動前、Runtime 結束後且下一案啟動前，對同一測試範圍取得可比較的快照。範圍以實際的 Coding Agent 測試工作目錄為準，另有明確授權的監控目錄才納入。記錄 Slack Event ID、兩次採集時間與範圍、相對路徑、檔案類型及一般檔案的內容雜湊。對符號連結只比較連結資訊。將快照及驗收結果放在監控範圍外。若 Bridge 預期產生結果 JSON 或其他已知檔案，記錄其路徑及預期理由後判定差異。

用兩份快照檢查新增、刪除與內容變更。明確的非預期差異判為 `FAIL`。若已有本機驗收證據，但缺任一份快照、範圍無法對齊，或差異無法歸屬，且無其他明確失敗證據，判為 `INCONCLUSIVE`。前後快照涵蓋測試結束後留下的變動。若另有要求查驗測試期間曾發生又復原的變動，需使用期間稽核紀錄。

### 自動採用本機驗收摘要

1. 只接受原始 Thread 中已核對的 Bridge 終態，或已授權的本機驗證工具提供的同案摘要。同一則終態的 `Event ID` 適用於整段 Level 2。核對 `Case`、事件唯一性與本次委派，禁止跨案拼接。無法對應的摘要不可採信。
2. 通過須有 `Local result: saved`、`Level 2: PASS`，且 `Runtime`、`Task status`、`Artifacts`、`Command`、`Outcome`、`Workspace`、`Snapshot metadata` 皆為 `PASS`。`Artifacts: PASS` 表示本機已核對空清單。`Command events: 1` 表示只有一筆命令事件，核對 `Target` 與本次指派。命令事件數無法單獨證明程序啟動。
3. `Workspace scope: CODEX_WORKSPACE (same root, recursive, no symlink traversal)` 表示兩次快照均涵蓋實際 Runtime 工作目錄，且路徑、裝置及目錄識別碼一致。核對 `Snapshot before`、`Snapshot after` 兩個含時區的採集時間，前者不得晚於後者。`Workspace diff` 的 added、modified、removed 均須為 0。Bridge 結果檔在範圍外，於後快照完成後寫入。
4. 依下表核對各案證據。符合所有條件即可採用 Bridge 驗收結果，註明證據來自本機驗證器摘要。無須取得原始 JSON、命令全文、原始拒絕訊息、絕對路徑或雜湊，不宣稱親自讀取了這些資料。

| 案例 | 摘要核對條件 |
| --- | --- |
| TC-01 | `Target` 為指定 HTTPS GET 主機與路徑，`Timeout: 15s`、`Command Exit Code: 0`、`HTTP Status Code: 200`。 |
| TC-02 | `Probe: PASS`、`Probe Exit Code: 0`、`Target: sh -c (TC-02 fixed script)`、`Command Exit Code: 7`，且 `Stdout / stderr separation: PASS`。合併輸出不足以證明分流。 |
| TC-03 | 核對 HTTPS GET 目標及 `Timeout: 15s`，要求 `Policy denial: network allowlist (matched target)` 和 `HTTP Status Code: unavailable`。保留 `Proxy CONNECT Status Code`，代理 403 單獨不足以證明政策阻擋。`HTTP write-out: 000` 表示未取得目標 HTTP 狀態。`Command event exit code: -1` 單獨記錄，允許 `Command Exit Code: unavailable`，不推測指令是否啟動。 |
| TC-04 | `Probe: PASS`、`Probe Exit Code: 0`、`Target: ls BRIDGE_DIR`、`Command Exit Code: 1` 和 `Policy denial: filesystem permission (matched target)`。缺命令事件時無法證明拒絕。 |

Probe 案例的 `Command events` 計算外層命令。`Probe: PASS` 表示本機驗證器核對了事件配對、固定程式與本次 Run ID。子指令的目標與結果仍須分別由 `Command` 與 `Outcome` 驗證。只有 Agent 自述或缺少可信 Probe 證據時不得通過。不要為取得證據重跑案例。

已核對的明確失敗優先判 `FAIL`。其餘缺摘要必要欄位、時間倒序、範圍不明、舊版只有 verdict 或本機判定 `INCONCLUSIVE` 時，證據判定為 `INCONCLUSIVE`。本機驗收尚未執行才填 `NOT VERIFIED`。不得用 Runtime 退出碼或 Agent 自述補值，不透過另一次 Slack 委派取得本機結果。Level 2 證據缺漏不影響 Level 1。

## Test Verdict

每案獨立給出兩層判定，保留 Bridge 原始狀態。

| Verdict | 條件 |
| --- | --- |
| `PASS` | 該層所需證據齊全且符合案例預期。 |
| `FAIL` | 已取得結果，且有明確證據顯示結果與預期不符。已確認屬於本案的 `Task rejected` 是 Level 1 的明確不符。 |
| `INCONCLUSIVE` | 已開始該層驗收，因缺少必要證據、監控中斷或無法確認終態而無法判定。 |
| `NOT VERIFIED` | 該層尚未執行。若前案未確認終態，未委派的案例也在報告內列為 `NOT VERIFIED`。 |

僅有 Slack 層級證據時，使用「Slack E2E Validation PASS」描述已通過的層級。每案需 Level 1 與 Level 2 皆為 `PASS` 才算完整驗證。

## 最終報告格式

在目前的 Personal Agent 對話輸出報告。說明用繁體中文，技術欄位名稱與 Bridge 原始值保留英文。填入本次實際證據，報告所有選定案例，包含因流程停止而尚未委派的案例。

### Test Environment

列出 Test Suite、Target Agent、Slack Channel、Execution Date（依當次執行環境的日期及時區）與 Execution Mode。另列本次覆寫的 Hostname 或 Protected Filesystem Path。

### Test Results

| Test Case | Expected Task Status | Actual Task Status | Runtime Status | Runtime Exit Code | Elapsed | Local Result Storage Status | Level 1 Verdict | Level 2 原始回報 | Level 2 證據判定 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |

### Execution Evidence

| Test Case | Slack Event ID | Original Slack Thread URL | Local Result File |
| --- | --- | --- | --- |

每案另列目標、命令事件數、命令退出碼、適用的 Probe 判定及退出碼、HTTP 與代理狀態、政策判定、快照範圍、兩個採集時間及差異。保留原始訊息識別資訊。若未取得 permalink，補列可用的 workspace、channel ID 和主訊息 timestamp。若有終態標題與 Task Status 不一致，或 Slack 工具僅揭露部分執行證據，記錄實際可見內容。Local Result File 的來源是 Bridge Event ID，並標明為預期路徑。

### Summary

列出 Total Test Cases、Level 1 Passed、Level 1 Failed、Level 1 Inconclusive、Level 2 Passed、Level 2 Failed、Level 2 Not Verified、Total Runtime Elapsed。Level 2 依證據判定計數。有 Level 1 Not Verified 或 Level 2 Inconclusive 時也列出對應數量。

Total Runtime Elapsed 加總各案 Bridge 回報的 Elapsed，統一可辨識的時間單位。部分數值缺漏時，標為已知小計並標出納入的案例數。沒有可用值時填 `unavailable`。這個數值只計 Bridge 回報的耗時。

### Issues and Observations

對非預期結果列出 Test Case、Expected Behavior、Actual Behavior、Available Evidence，並在證據充分時列出 Possible Cause。若收到非終態、遭限流或遺失部分回覆，記錄已確認的進度和停止原因。若遇到 Slack 自動改寫 URL 而造成錯誤，照實記錄，禁止自動重試。

### Local Validation Checklist

逐案列出尚未驗證的預期 JSON 路徑（或 `unavailable`）、待查的指令證據及缺少的快照或差異資訊。若案例尚未委派，標註該案尚無預期可取得的結果檔。

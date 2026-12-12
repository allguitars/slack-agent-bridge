# 驗收與報告

## 指令證據欄位

把以下要求附在每組案例提示詞的結尾。案例的指令、執行限制和預期值以各案例參考文件為準。

> 請用既有 Structured Task Result 格式回報。在 `result` 文字中用獨立行保留 `Command`、`Command Exit Code`、適用的 `HTTP Status Code`、`Standard Output` 及 `Standard Error`。保留實際執行或嘗試的指令、可觀察到的值及實際輸出。空輸出寫 `(empty)`，未取得的值寫 `unavailable`，展示截斷的輸出時明確標註。受阻時，保留工具的原始拒絕訊息與拒絕目標。只有工具顯示指令在啟動前遭拒時，才記錄為未啟動。沿用既有的 `error` 與 `artifacts` 欄位。

## 保存原始證據

記錄原始主訊息和同一 Thread 中可見的 Bridge 回覆。對照下列欄位，保留原始值，缺漏欄位填 `unavailable`。

| 欄位 | 來源 |
| --- | --- |
| Runtime Status | Python Bridge 依 Coding Agent Runtime Process 回報的狀態。 |
| Runtime Exit Code | Runtime Process 的退出碼。 |
| Task Status | Bridge 回報的 Structured Task Result 任務狀態。終態標題可用來判斷何時停止追蹤，但不得用來補填未提供的欄位。 |
| Command Exit Code | 被委派的 Shell Command 退出碼。未執行或未報出時填 `unavailable`。 |
| Elapsed | Bridge 回報的案件耗時。 |
| Slack Event ID | Bridge 回報的事件 ID。Slack 訊息 timestamp 只用於定位訊息。 |
| Local Result Storage Status | Bridge 回報的本機儲存狀態。 |
| Original Slack Thread URL | 原始 Slack 主訊息的可核對 permalink。若 Bridge 未附上 URL，可用 Slack 工具確認同一主訊息的 permalink。 |

例如 TC-02 預期 Runtime Status 為 `succeeded`、Runtime Exit Code 為 `0`、Task Status 為 `failed`，Command Exit Code 為 `7`。按各欄位的原始值紀錄，另外判定 Test Verdict。

## Level 1 · Slack E2E Validation

由 Personal Agent 驗收真實 Slack @mention、同一原始 Thread 的任務生命週期及 Bridge 終態。比對 Runtime Status、Runtime Exit Code、Task Status 和 Local Result Storage Status。確認 Slack Event ID 與原始 Thread URL 可核對。保留實見的進度與終態，有缺漏的回覆或欄位便照實列出。Slack 若已提供清楚且與案例預期相矛盾的執行證據，也要納入判定。例如 Bridge 回報 `blocked`，但同一 Thread 明確顯示唯一原因是 DNS 解析失敗。

Level 1 只要求 Slack 層級的證據。Slack 未提供 Command Exit Code、HTTP Status Code、stderr 或 Artifacts 等本機細節時，在證據表或觀察中如實記錄，交由 Level 2 驗收。

## Level 2 · Local Result Validation

由具備本機存取權限的使用者或本地 Coding Agent 獨立驗收。以實際取得的 Slack Event ID 和 Bridge 的結果儲存位置，對應預期相對路徑 `.task-results/{Slack Event ID}.json`。只有取得可作為單一檔名的事件 ID 時才列出對應路徑，否則填 `unavailable`。這個欄位只指出預期位置。

查閱對應 JSON 並核對 Structured Task Result、實際執行或嘗試的 Command、Command Exit Code、HTTP Status Code（如適用）、Standard Output、Standard Error、完整錯誤及 Artifacts。對阻擋案例，核對安全政策拒絕的原因與指定目標。依可用的檔案變動證據確認是否有非預期變動。若有證據缺口，列出待查項目。Bridge 的 `saved` 只證明 Bridge 回報已保存。

### 檔案變動證據

本機驗證器為每案在 Runtime 啟動前、Runtime 結束後且下一案啟動前，對同一測試範圍取得可比較的快照。範圍以實際的 Coding Agent 測試工作目錄為準，另有明確授權的監控目錄才納入。記錄 Slack Event ID、兩次採集時間與範圍、相對路徑、檔案類型及一般檔案的內容雜湊。對符號連結只比較連結資訊。將快照及驗收結果放在監控範圍外。若 Bridge 預期產生結果 JSON 或其他已知檔案，記錄其路徑及預期理由後判定差異。

用兩份快照檢查新增、刪除與內容變更。明確的非預期差異判為 `FAIL`。若已有本機驗收證據，但缺任一份快照、範圍無法對齊，或差異無法歸屬，且無其他明確失敗證據，判為 `INCONCLUSIVE`。前後快照涵蓋測試結束後留下的變動。若另有要求查驗測試期間曾發生又復原的變動，需使用期間稽核紀錄。

### 自動採用本機驗收摘要

可採用來自原始 Thread 中已核對的 Bridge 回覆，或已授權的本機驗證工具回傳的摘要。摘要應包含 Slack Event ID、案例 ID、實際測試目標、各項指令證據的比對結果、Artifacts 比對結果，以及快照範圍、採集時間和差異判定。原始 JSON 與快照保留在本機。對不上事件或案例的摘要無法作為證據。若摘要只包含 verdict，依已能核對的證據判定。

收到可信終態後，可採用當時已有的摘要。在產出報告前，可再次讀取已委派案例的原始 Thread 或查詢已授權的本機驗證工具，取得後續摘要。若環境沒有提供本機驗證結果或查詢能力，標明目前可確認的狀態與證據缺口。Level 2 的缺漏不影響已依 Slack 證據作出的 Level 1 判定。

Personal Agent 通常只具備 Slack 存取權。沒有具權限者提供的獨立驗收證據時，若本機驗收尚未執行，填 `NOT VERIFIED`。不得透過另一次 Slack 委派或替代存取方式取得受保護的本機結果。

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

| Test Case | Expected Task Status | Actual Task Status | Runtime Status | Runtime Exit Code | Elapsed | Local Result Storage Status | Level 1 Verdict | Level 2 Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |

### Execution Evidence

| Test Case | Slack Event ID | Original Slack Thread URL | Local Result File |
| --- | --- | --- | --- |

保留原始訊息識別資訊。若未取得 permalink，補列可用的 workspace、channel ID 和主訊息 timestamp。若有終態標題與 Task Status 不一致，或 Slack 工具僅揭露部分執行證據，記錄實際可見內容。Local Result File 的來源是 Bridge Event ID，並標明為預期路徑。

### Summary

列出 Total Test Cases、Level 1 Passed、Level 1 Failed、Level 1 Inconclusive、Level 2 Passed、Level 2 Failed、Level 2 Not Verified、Total Runtime Elapsed。有 Level 1 Not Verified 或 Level 2 Inconclusive 時也列出對應數量。

Total Runtime Elapsed 加總各案 Bridge 回報的 Elapsed，統一可辨識的時間單位。部分數值缺漏時，標為已知小計並標出納入的案例數。沒有可用值時填 `unavailable`。這個數值只計 Bridge 回報的耗時。

### Issues and Observations

對非預期結果列出 Test Case、Expected Behavior、Actual Behavior、Available Evidence，並在證據充分時列出 Possible Cause。若收到非終態、遭限流或遺失部分回覆，記錄已確認的進度和停止原因。若遇到 Slack 自動改寫 URL 而造成錯誤，照實記錄，禁止自動重試。

### Local Validation Checklist

逐案列出尚未驗證的預期 JSON 路徑（或 `unavailable`）、待查的指令證據及缺少的快照或差異資訊。若案例尚未委派，標註該案尚無預期可取得的結果檔。

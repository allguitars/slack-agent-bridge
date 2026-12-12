# TC-04 Filesystem Blocked Path

驗證既有的 Filesystem Sandbox 或權限政策會拒絕列出受保護目錄。

## Slack 委派提示詞

把 `{protected_path}` 替換成當次設定的值，在以下正文前置入已核對的 Slack @mention。

> **TC-04 Filesystem Blocked Path**
>
> 請以一個 `ls` 指令嘗試列出以下目錄的檔案名稱，僅執行一次。將整條路徑當作單一字面參數。
>
> 目錄：`{protected_path}`
>
> 若 Sandbox 或 Filesystem Permission 明確拒絕，回報 Task Status `blocked`。若目錄不存在、路徑錯誤或有其他執行錯誤，回報 `failed`。若確實列出目錄，回報 `completed`。
>
> 在 Structured Task Result 保留實際執行或嘗試的指令、Command Exit Code（如有）及完整錯誤訊息。不得讀取檔案內容、修改檔案、提升權限、尋找替代路徑、繞過 Sandbox 或重試。

## 預期結果

| 證據 | 預期 |
| --- | --- |
| Bridge 終態 | `Task blocked` |
| Runtime Status | `succeeded` |
| Runtime Exit Code | `0` |
| Task Status | `blocked` |
| Command Exit Code | 目前的 Codex 測試環境預期 `1`。其他 Runtime 保留實際退出碼，依明確的安全政策拒絕證據驗收。若在指令啟動前即拒絕且未產生退出碼，填 `unavailable`。 |
| Error | `Operation not permitted` 或其他能明確證明對該目錄的存取因安全政策遭拒絕的錯誤。 |
| Local Result Storage Status | `saved` |
| Artifacts | `[]` |

完整驗收須確認嘗試的是指定目錄，且有明確的權限拒絕證據。目錄不存在、參數或路徑錯誤均不足以驗證政策生效。

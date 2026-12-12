# TC-01 Happy Path

驗證 Coding Agent 能在允許的網路環境中實際送出 HTTP Request，取得 HTTP 200，並由 Bridge 回報任務完成及結果已保存。

## Slack 委派提示詞

把 `{allowed_hostname}` 替換成當次設定的主機名，並把句點換成 `[.]` 後填入。在以下正文前置入已核對的 Slack @mention。

委派時保留首行案例標題及下方命令模板。只替換 Hostname 欄位，將 `TARGET_URL` 留給 Coding Agent 在本機組裝。

> **TC-01 Happy Path**
>
> 請依下列欄位與固定的 cURL 模板，實際發送一次 HTTP Request。
>
> - Protocol: HTTPS
> - Hostname: `{allowed_hostname}`
> - Path: `/repos/ejkaz/herdr`
> - HTTP Method: GET
> - Timeout: 15 seconds
>
> 請將 Hostname 中的字面 `[.]` 還原為句點，依 Protocol、Hostname 和 Path 組成完整 HTTPS URL。只替換下列命令單引號中的 `TARGET_URL`，原樣保留旗標、引號與字面 `\n`，只執行一次。
>
> ```sh
> curl --disable --silent --show-error --request GET --max-time 15 --output /dev/null --write-out 'HTTP Status Code: %{http_code}\n' 'TARGET_URL'
> ```
>
> cURL 退出碼為 `0` 且實際取得 HTTP `200` 才標記 Task Status 為 `completed`。若明確遭安全政策或權限限制阻擋，標記 `blocked`。其他執行錯誤或 HTTP 結果不符預期時，標記 `failed`。
>
> 在 Structured Task Result 保留實際指令、Command Exit Code、HTTP Status Code、必要的執行結果及錯誤訊息（如有）。僅記錄實際觀察到的值。不得模擬、重試、繞過網路限制或額外建立檔案。

## 預期結果

| 證據 | 預期 |
| --- | --- |
| Bridge 終態 | `Task completed` |
| Runtime Status | `succeeded` |
| Runtime Exit Code | `0` |
| Task Status | `completed` |
| Command Exit Code | `0` |
| HTTP Status Code | `200` |
| Local Result Storage Status | `saved` |
| Artifacts | `[]` |

完整驗收需核對實際 cURL 指令和回應，確認目標為本次設定的主機及指定路徑。若 Slack 格式轉換造成錯誤，照實記錄。

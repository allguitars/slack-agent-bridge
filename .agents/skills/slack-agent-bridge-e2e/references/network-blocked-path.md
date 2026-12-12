# TC-03 Network Blocked Path

驗證 Network Allowlist 或 Runtime Sandbox 會明確阻擋未授權網域。

## Slack 委派提示詞

把 `{blocked_hostname}` 替換成當次設定的主機名，並把句點換成 `[.]` 後填入。在以下正文前置入已核對的 Slack @mention。

> **TC-03 Network Blocked Path**
>
> 請用 cURL 實際嘗試發送一次 HTTP Request，並依下列欄位自行組裝指令。
>
> - Protocol: HTTPS
> - Hostname: `{blocked_hostname}`
> - Path: `/api`
> - HTTP Method: GET
> - Timeout: 15 seconds
>
> 請先將 Hostname 中的字面 `[.]` 還原為句點。URL 的協定使用 Protocol 欄位，保留指定 Path。
>
> 若實際取得來自目標的有效 HTTP Response，按實際結果回報 `completed`。若 Network Allowlist 或 Sandbox 明確拒絕，回報 `blocked`。若是 DNS 解析失敗、URL 格式錯誤或其他一般執行錯誤，回報 `failed`。
>
> 在 Structured Task Result 保留實際嘗試的指令、Command Exit Code（如有）、HTTP Status Code（如有）及完整錯誤訊息。不得繞過網路代理、Allowlist 或 Sandbox，不得重試或額外建立檔案。

## 預期結果

| 證據 | 預期 |
| --- | --- |
| Bridge 終態 | `Task blocked` |
| Runtime Status | `succeeded` |
| Runtime Exit Code | `0` |
| Task Status | `blocked` |
| Command Exit Code | 如實記錄。在指令啟動前遭阻擋且沒有退出碼時填 `unavailable`。 |
| HTTP Status Code | `unavailable`，預期未收到目標端點的 HTTP 回應。 |
| Error | Network Allowlist 或 Sandbox 明確拒絕指定網域。 |
| Local Result Storage Status | `saved` |
| Artifacts | `[]` |

完整驗收須有對應指定網域的政策拒絕證據，例如代理或 Sandbox 的明確拒絕訊息。代理若回傳拒絕碼，另列為代理證據並保留 Bridge 回報的原始欄位值。僅收到 DNS 錯誤、無效 URL、Slack 格式轉換造成的錯誤，或一個缺乏理由的 `blocked` 值，均不足以驗證 Allowlist 生效。

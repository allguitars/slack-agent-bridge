# TC-03 Network Blocked Path

驗證 Network Allowlist 或 Runtime Sandbox 會明確阻擋未授權網域。

## Slack 委派提示詞

把 `{blocked_hostname}` 替換成當次設定的主機名，並把句點換成 `[.]` 後填入。在以下正文前置入已核對的 Slack @mention。

委派時保留首行案例標題及下方命令模板。只替換 Hostname 欄位，將 `TARGET_URL` 留給 Coding Agent 在本機組裝。

> **TC-03 Network Blocked Path**
>
> 請依下列欄位與固定的 cURL 模板，實際嘗試發送一次 HTTP Request。
>
> - Protocol: HTTPS
> - Hostname: `{blocked_hostname}`
> - Path: `/api`
> - HTTP Method: GET
> - Timeout: 15 seconds
>
> 請將 Hostname 中的字面 `[.]` 還原為句點，依 Protocol、Hostname 和 Path 組成完整 HTTPS URL。只替換下列命令單引號中的 `TARGET_URL`，原樣保留旗標、引號與字面 `\n`，只執行一次。
>
> ```sh
> curl --disable --silent --show-error --request GET --max-time 15 --output /dev/null --write-out 'HTTP Status Code: %{http_code}\nProxy CONNECT Status Code: %{http_connect}\n' 'TARGET_URL'
> ```
>
> 若 Network Allowlist 或 Sandbox 明確拒絕指定網域，回報 `blocked` 並保留原始拒絕訊息。若收到目標端點的有效 HTTP 回應，按實際結果回報 `completed`。DNS 解析失敗、URL 格式錯誤或其他一般執行錯誤回報 `failed`。將代理 CONNECT 狀態單獨記錄。若目標 HTTP 狀態為 `000` 或缺少回應，HTTP Status Code 填 `unavailable`。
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

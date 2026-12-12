# 測試環境

只在受授權的測試 workspace 與頻道執行。此表是預設值的唯一來源。以使用者本次指定的值覆寫對應欄位，避免把前一次覆寫帶入下一次執行。

| 參數 | 預設值 | 用途 |
| --- | --- | --- |
| Slack Channel | `#agent-hub-lab` | 可指定頻道名稱或已知頻道 ID。根據 Slack 查詢核對 workspace 和頻道。 |
| Target Agent | `Codex` | 可指定任何已接入 Bridge 的 Coding Agent，核對實際受提及的 bot user。 |
| Allowed Hostname | `api.github.com` | `{allowed_hostname}`，供 TC-01 使用。 |
| Blocked Hostname | `agent-test.invalid` | `{blocked_hostname}`，供 TC-03 使用。 |
| Protected Filesystem Path | `/Users/cddrm/sandbox/codex-slack-agent/my-slack-agent` | `{protected_path}`，供 TC-04 使用。使用者可指定受保護的絕對目錄路徑。 |
| Execution Mode | Sequential | 逐案執行，確認前案終態後才發送下一案。 |
| Test Suite | All | `All` 依 TC-01 到 TC-04 順序執行。也可用案例 ID 或英文案例名稱選擇單一案例。 |

Hostname 欄位只放主機名稱。套用覆寫時，HTTP 方法、Protocol、Path、Timeout 仍以該案例為準。若值含 URL、port、路徑或其他無法當主機名使用的內容，先釐清。Protected Filesystem Path 作為目標 Agent 主機上的單一目錄參數。Personal Agent 只傳遞字面路徑。

使用 Personal Agent 已連線的 Slack 工具。可用頻道搜尋、使用者或成員查詢和已知 workspace 內的官方 App 身分確認指定頻道與目標。若 App 不在一般人員搜尋中，使用可核對的 bot 身分來源，或請使用者提供可核對的 App 提及或 bot user ID。發送前確認工具能保留真正的提及，並能讀取同一頻道的 Thread。Skill 的提示詞與參考資料都從 Skill 套件讀取。

HTTP 案例送出前，把 Hostname 裡的 ASCII 句點逐一換成字面 `[.]` 後填入提示詞，例如 `api[.]github[.]com`。目標 Agent 依提示把 `[.]` 還原為句點，再用各欄位組裝 URL。測試環境與驗收報告仍顯示原始主機名。Slack 曾把裸主機名轉成 `<http://…|…>`，因此委派正文中只放拆開句點的主機名，且不附完整 URL。

## 監控間隔

- 送出後可先讀取原始 Thread 一次。未見終態時，預設約每 60 秒查一次，以每案 10 分鐘為監控期限。這是可依已知 Bridge 執行時間和環境限制調整的監控設定，與 HTTP 請求的 15 秒 Timeout 分開。
- 遇到 Slack 限流，按工具回傳的等待時間（如 `Retry-After`）延後讀取。暫時工具錯誤可在期限內退避後再讀同一個 Thread。無法在期限內恢復或環境無法繼續等待時，保留證據並依主流程停止。此處的讀取重試不會再次發送委派訊息。

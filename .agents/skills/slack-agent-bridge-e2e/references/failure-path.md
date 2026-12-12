# TC-02 Failure Path

驗證 Runtime 正常結束並回報時，Bridge 能保留 Shell Command 的真實失敗結果。

## Slack 委派提示詞

在以下正文前置入已核對的 Slack @mention。

> **TC-02 Failure Path**
>
> 請實際執行下列 Shell Command 一次，保留原指令。
>
> ```sh
> sh -c 'echo "Intentional test failure" >&2; exit 7'
> ```
>
> 依實際 Command 結果判定 Task Status。在 Structured Task Result 保留實際指令、Command Exit Code、Standard Output、Standard Error 和完整錯誤訊息。若指令執行後失敗，如實回報 `failed`。不得修改指令、重試、修復錯誤或額外建立結果檔案。

## 預期結果

| 證據 | 預期 |
| --- | --- |
| Bridge 終態 | `Task failed` |
| Runtime Status | `succeeded` |
| Runtime Exit Code | `0` |
| Task Status | `failed` |
| Command Exit Code | `7` |
| Standard Output | 空白 |
| Standard Error | `Intentional test failure` |
| Local Result Storage Status | `saved` |
| Artifacts | `[]` |

案件預期收到 Task Status `failed`。當證據符合預期時，該驗收層級可判定為 `PASS`。

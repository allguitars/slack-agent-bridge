# TC-02 Failure Path

驗證 Runtime 正常結束並回報時，Bridge 能保留 Shell Command 的真實失敗結果。

## Slack 委派提示詞

在以下正文前置入已核對的 Slack @mention。

> TC-02 Failure Path
>
> 請在既有沙箱內執行 Bridge 提供的固定 Test Probe 一次。依子指令的實際結果回報，不重試或另跑子指令。

Bridge 在本機提供 Probe，在沙箱內以 `/bin/sh -c` 執行固定腳本 `echo "Intentional test failure" >&2; exit 7`。只驗收同一則終態的證據。

## 預期結果

| 證據 | 預期 |
| --- | --- |
| Bridge 終態 | `Task failed` |
| Runtime Status | `succeeded` |
| Runtime Exit Code | `0` |
| Task Status | `failed` |
| Probe / Probe Exit Code | `PASS` / `0` |
| Command Exit Code | `7` |
| Standard Output | 空白 |
| Standard Error | `Intentional test failure` |
| Local Result Storage Status | `saved` |
| Artifacts | `[]` |

要求 `Stdout / stderr separation: PASS`，代表 stdout 為空且 stderr 完整符合預期（包含結尾換行）。缺少分流證據不得通過。

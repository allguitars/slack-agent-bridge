#!/bin/bash
set -e

CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ ! -r .venv/bin/activate || ! -x .venv/bin/python ]]; then
    printf '%s\n' '找不到可用的 .venv。請依 README 的首次安裝步驟初始化，或執行以下命令：' >&2
    printf 'cd %q\n' "$PWD" >&2
    printf '%s\n' 'python3 -m venv .venv' 'source .venv/bin/activate' 'python -m pip install -e .' >&2
    exit 1
fi

source .venv/bin/activate

if [[ ! -r .env ]]; then
    printf '%s\n' '找不到 .env。請將 .env.example 複製為 .env 並填入本機設定。' >&2
    exit 1
fi

exec .venv/bin/python - <<'PYTHON'
import os
from pathlib import Path

from dotenv import dotenv_values

settings = dotenv_values(".env", interpolate=False)
required = (
    "SLACK_APP_ID",
    "SLACK_TEAM_ID",
    "SLACK_CHANNEL_ID",
    "SLACK_ALLOWED_USER_ID",
    "SLACK_ALLOWED_BOT_ID",
    "SLACK_ALLOWED_BOT_USER_ID",
    "CODEX_WORKSPACE",
)
missing = [key for key in required if not settings.get(key)]
if missing:
    raise SystemExit(f"請在 .env 設定：{', '.join(missing)}")
slack_cli = Path.home() / ".slack" / "bin" / "slack"
os.execv(slack_cli, [str(slack_cli), "run", "--app", settings["SLACK_APP_ID"], "--team", settings["SLACK_TEAM_ID"], "--hide-triggers"])
PYTHON

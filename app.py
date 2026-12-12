import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from html import escape, unescape
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from time import monotonic
from typing import TypedDict, cast

from dotenv import dotenv_values
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackClientError

LOGGER = logging.getLogger(__name__)
BRIDGE_DIR = Path(__file__).resolve().parent
CODEX_TIMEOUT_SECONDS = 120
TASK_RESULT_SCHEMA = BRIDGE_DIR / "task-result.schema.json"
TASK_RESULT_VALIDATOR = Draft202012Validator(json.loads(TASK_RESULT_SCHEMA.read_text(encoding="utf-8")))
RUNTIME_INSTRUCTIONS = (
    "Focus on the assigned task. Set task_status from the observed execution outcome. "
    "Use completed only if every requested part succeeded. Use failed for an execution failure and blocked "
    "if a missing prerequisite or approval prevents completion. For partial work, explain what was and was "
    "not completed and use failed or blocked. Do not fabricate results, error messages, or artifacts. "
    "Preserve the observed error message and code when available; use null for an unknown code. "
    "Return the full result, including multiline output, in result. List only actual artifacts using absolute paths. "
    "If completed, set error to null; if failed or blocked, provide error. "
    "Do not use Slack tools or any other means to send Slack messages. "
    "The Python Bridge saves your structured result locally and posts only status to Slack."
)


class TaskError(TypedDict):
    code: str | None
    message: str


class TaskResult(TypedDict):
    task_status: str
    summary: str
    result: str | None
    error: TaskError | None
    artifacts: list[str]


@dataclass(frozen=True)
class ExecutionResult:
    runtime_status: str
    exit_code: int | None
    elapsed: float
    task: TaskResult | None = None
    detail: str | None = None


def read_task_result(result_path: Path) -> TaskResult:
    try:
        output = result_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError("Codex CLI 沒有產生結構化結果。") from None
    except UnicodeError:
        raise ValueError("Codex CLI 的結果並非有效的 UTF-8 JSON。") from None
    except OSError:
        raise ValueError("無法讀取 Codex CLI 的結果檔。") from None
    if not output.strip():
        raise ValueError("Codex CLI 的結構化結果為空。")
    try:
        task = json.loads(output)
    except (ValueError, RecursionError):
        raise ValueError("Codex CLI 的結果並非有效的 JSON。") from None
    try:
        TASK_RESULT_VALIDATOR.validate(task)
    except ValidationError as error:
        field = ".".join(str(part) for part in error.absolute_path) or "root"
        raise ValueError(f"結構化結果不符合 JSON Schema（{field}）。") from None
    if not task["summary"].strip() or any(not Path(path).is_absolute() for path in task["artifacts"]):
        raise ValueError("結構化結果需要非空摘要與絕對 Artifact 路徑。")
    error = task["error"]
    if task["task_status"] == "completed":
        if error is not None:
            raise ValueError("completed 狀態的 error 必須為 null。")
    elif error is None or not error["message"].strip():
        raise ValueError("failed 與 blocked 狀態必須提供錯誤訊息。")
    return cast(TaskResult, task)


def network_domains(value: str) -> dict[str, str]:
    domains = {}
    for entry in value.split(","):
        host = entry.strip().lower()
        if not host:
            continue
        if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
            raise ValueError("CODEX_NETWORK_ALLOWED_HOSTS must contain exact DNS names.")
        domains[host] = "allow"
    return domains


def run_codex(
    executable: str, workspace: Path, prompt: str, *, on_start: Callable[[], None], domains: dict[str, str] | None = None
) -> ExecutionResult:
    child_env = {
        key: os.environ[key]
        for key in ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME")
        if key in os.environ
    }
    codex_home = Path(child_env.get("CODEX_HOME", str(Path.home() / ".codex"))).resolve()
    protected_paths = (BRIDGE_DIR, Path.home() / ".slack", codex_home / "auth.json")
    denied = ",".join(f'{json.dumps(str(path), ensure_ascii=False)}="deny"' for path in protected_paths)
    permissions = '{":tmpdir"="read",":slash_tmp"="read",":workspace_roots"={"."="write"},' + denied + "}"
    domain_rules = ",".join(f'{json.dumps(host)}="allow"' for host in (domains or {}))
    network_enabled = "true" if domains else "false"
    started_at = monotonic()
    try:
        with TemporaryDirectory(prefix="codex-task-result-", dir="/tmp") as directory:
            result_path = Path(directory).resolve() / "result.json"
            command = [
                executable,
                "--ask-for-approval",
                "never",
                "exec",
                "--skip-git-repo-check",
                "--ignore-user-config",
                "--ephemeral",
                "--disable",
                "plugins",
                "--disable",
                "hooks",
                "--color",
                "never",
                "-c",
                'web_search="disabled"',
                "-c",
                "mcp_servers={}",
                "-c",
                'default_permissions="slack-workspace"',
                "-c",
                'permissions.slack-workspace.extends=":workspace"',
                "-c",
                f"permissions.slack-workspace.filesystem={permissions}",
                "-c",
                f"permissions.slack-workspace.network.enabled={network_enabled}",
                "-c",
                "features.network_proxy=true",
                "-c",
                "permissions.slack-workspace.network.allow_local_binding=false",
                "-c",
                "permissions.slack-workspace.network.enable_socks5=false",
                "-c",
                f"permissions.slack-workspace.network.domains={{{domain_rules}}}",
                "-c",
                f"developer_instructions={json.dumps(RUNTIME_INSTRUCTIONS, ensure_ascii=False)}",
                "--output-schema",
                str(TASK_RESULT_SCHEMA),
                "--output-last-message",
                str(result_path),
                "-",
            ]
            with subprocess.Popen(
                command,
                cwd=workspace,
                env=child_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                start_new_session=True,
            ) as process:
                on_start()
                try:
                    process.communicate(prompt, timeout=CODEX_TIMEOUT_SECONDS)
                except (subprocess.TimeoutExpired, OSError) as error:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    if isinstance(error, subprocess.TimeoutExpired):
                        status, detail = "timed_out", f"Codex 執行超過 {CODEX_TIMEOUT_SECONDS} 秒，已停止。"
                    else:
                        status, detail = "failed", f"與 Codex 程序通訊失敗（{type(error).__name__}）。"
                    return ExecutionResult(status, process.returncode, monotonic() - started_at, detail=detail)

            elapsed = monotonic() - started_at
            if process.returncode != 0:
                return ExecutionResult(
                    "failed", process.returncode, elapsed, detail=f"Codex CLI 結束，狀態碼 {process.returncode}。"
                )
            try:
                task = read_task_result(result_path)
            except ValueError as error:
                return ExecutionResult("succeeded", 0, elapsed, detail=str(error))
            return ExecutionResult("succeeded", 0, elapsed, task=task)
    except OSError as error:
        return ExecutionResult(
            "start_failed", None, monotonic() - started_at, detail=f"Codex Runtime 無法啟動（{type(error).__name__}）。"
        )


def format_execution(execution: ExecutionResult, event_id: str, *, saved: bool) -> tuple[str, str]:
    task = execution.task if execution.runtime_status == "succeeded" and execution.exit_code == 0 else None
    status = task["task_status"] if task else "unavailable"
    exit_code = execution.exit_code if execution.exit_code is not None else "N/A"
    lines = [
        f"Runtime Status: {execution.runtime_status}",
        f"Runtime Exit Code: {exit_code}",
        f"Task Status: {status}",
        f"Elapsed: {execution.elapsed:.1f}s",
        f"Event ID: {event_id}",
        f"Local result: {'saved' if saved else 'unavailable'}",
    ]
    return (f"Task {status}" if task else "Task failed"), "\n".join(lines)


def save_execution(directory: Path, event_id: str, execution: ExecutionResult) -> None:
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise PermissionError("Result directory must be private")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
        temporary_path = Path(file.name)
        try:
            json.dump(asdict(execution), file, ensure_ascii=False, indent=2)
            file.close()
            temporary_path.replace(directory / f"{event_id}.json")
        finally:
            temporary_path.unlink(missing_ok=True)


def claim_event(event_store: Path, event_id: str) -> bool:
    with closing(sqlite3.connect(event_store)) as database, database:
        cursor = database.execute("INSERT OR IGNORE INTO slack_events (event_id) VALUES (?)", (event_id,))
        return cursor.rowcount == 1


def register_listener(
    app: App,
    *,
    team_id: str,
    channel_id: str,
    user_id: str,
    allowed_bots: dict[str, str],
    executable: str,
    workspace: Path,
    event_store: Path,
    domains: dict[str, str] | None = None,
) -> None:
    with closing(sqlite3.connect(event_store)) as database, database:
        database.execute("CREATE TABLE IF NOT EXISTS slack_events (event_id TEXT PRIMARY KEY)")
    running = Lock()

    @app.event("app_mention")
    def handle_mention(body, event, context, say):
        event_id = body.get("event_id")
        sender_id = event.get("user")
        bot_id = event.get("bot_id")
        event_channel = event.get("channel")
        subtype = event.get("subtype")
        LOGGER.info(
            "Received Slack event event_id=%r type=%r user_id=%r bot_id=%r channel_id=%r",
            event_id,
            event.get("type"),
            sender_id,
            bot_id,
            event_channel,
        )

        rejection = None
        if body.get("team_id") != team_id:
            rejection = "workspace_not_allowed"
        elif event_channel != channel_id:
            rejection = "channel_not_allowed"
        elif bot_id and (bot_id not in allowed_bots or sender_id not in (None, allowed_bots[bot_id])):
            rejection = "bot_not_allowed"
        elif not bot_id and sender_id != user_id:
            rejection = "user_not_allowed"
        if rejection:
            LOGGER.info("Rejected Slack event event_id=%r reason=%s", event_id, rejection)
            return

        thread_ts = event.get("thread_ts") or event.get("ts")
        if not thread_ts:
            LOGGER.info("Rejected Slack event event_id=%r reason=missing_thread_timestamp", event_id)
            return

        def report(status: str, detail: str = "") -> None:
            if status == "Task rejected":
                LOGGER.info("%s event_id=%r reason=%s", status, event_id, detail)
            else:
                LOGGER.info("%s event_id=%r", status, event_id)
            message = escape(f"{status}\n\n{detail}".rstrip(), quote=False)
            try:
                say(text=message, thread_ts=thread_ts, mrkdwn=False, unfurl_links=False, unfurl_media=False)
            except (SlackClientError, OSError) as error:
                LOGGER.warning(
                    "Slack status delivery failed event_id=%r status=%s error=%s", event_id, status, type(error).__name__
                )

        if not isinstance(event_id, str) or not re.fullmatch(r"Ev[A-Za-z0-9]+", event_id):
            report("Task rejected", "缺少有效的 Slack Event ID。")
            return
        try:
            if not claim_event(event_store, event_id):
                LOGGER.info("Ignored Slack event event_id=%r reason=duplicate_event", event_id)
                return
        except sqlite3.Error as error:
            LOGGER.error("Event deduplication failed event_id=%r error=%s", event_id, type(error).__name__)
            report("Task rejected", "目前無法驗證 Slack Event ID 是否重複。")
            return

        mention = f"<@{context.bot_user_id}>"
        raw_text = event.get("text") or ""
        if subtype and not (bot_id and subtype == "bot_message"):
            report("Task rejected", "不支援此 Slack 事件子類型。")
            return
        if not context.bot_user_id or mention not in raw_text:
            report("Task rejected", "訊息未提及 Codex。")
            return
        prompt = unescape(raw_text.replace(mention, "", 1)).strip()
        if not prompt:
            report("Task rejected", "請在提及後加上要執行的任務。")
            return
        if not running.acquire(blocking=False):
            report("Task rejected", "Codex 正在處理另一則任務。完成後可以重新指派。")
            return

        try:
            report("Task accepted")
            execution = run_codex(executable, workspace, prompt, on_start=lambda: report("Task started"), domains=domains)
            saved = True
            try:
                save_execution(event_store.parent / ".task-results", event_id, execution)
            except OSError as error:
                LOGGER.error("Local result save failed event_id=%r error=%s", event_id, type(error).__name__)
                saved = False
            report(*format_execution(execution, event_id, saved=saved))
        finally:
            running.release()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    file_settings = dotenv_values(BRIDGE_DIR / ".env", interpolate=False)
    settings = {**os.environ, **{key: value for key, value in file_settings.items() if value is not None}}
    workspace = Path(settings["CODEX_WORKSPACE"]).expanduser().resolve(strict=True)
    if not workspace.is_dir():
        raise SystemExit("CODEX_WORKSPACE must be an existing directory")
    if workspace in (BRIDGE_DIR, *BRIDGE_DIR.parents) or workspace.is_relative_to(BRIDGE_DIR):
        raise SystemExit("CODEX_WORKSPACE must be a dedicated directory outside the Bot repository and its parents")
    try:
        domains = network_domains(settings.get("CODEX_NETWORK_ALLOWED_HOSTS", ""))
    except ValueError as error:
        raise SystemExit(str(error)) from None

    executable = shutil.which(settings.get("CODEX_BIN", "codex"))
    if not executable:
        raise SystemExit("Codex CLI was not found in PATH")

    app = App(token=os.environ.get("SLACK_BOT_TOKEN") or settings["SLACK_BOT_TOKEN"])
    register_listener(
        app,
        team_id=settings["SLACK_TEAM_ID"],
        channel_id=settings["SLACK_CHANNEL_ID"],
        user_id=settings["SLACK_ALLOWED_USER_ID"],
        allowed_bots={settings["SLACK_ALLOWED_BOT_ID"]: settings["SLACK_ALLOWED_BOT_USER_ID"]},
        executable=str(Path(executable).absolute()),
        workspace=workspace,
        event_store=BRIDGE_DIR / "slack-events.db",
        domains=domains,
    )
    SocketModeHandler(app, os.environ.get("SLACK_APP_TOKEN") or settings["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()

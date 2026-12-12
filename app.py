import json
import logging
import os
import re
import secrets
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from html import escape, unescape
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import TypedDict, cast

from dotenv import dotenv_values
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackClientError

from codex_adapter import CodexAdapter
from e2e_probe import PROBE_CASES, PROBE_VERSION, Probe
from level2 import format_level2, select_case
from runtime_adapter import RuntimeAdapter, RuntimeDiagnostics, RuntimeResult
from workspace_evidence import capture_snapshot

LOGGER = logging.getLogger(__name__)
BRIDGE_DIR = Path(__file__).resolve().parent
TASK_RESULT_SCHEMA = BRIDGE_DIR / "task-result.schema.json"
TASK_RESULT_VALIDATOR = Draft202012Validator(json.loads(TASK_RESULT_SCHEMA.read_text(encoding="utf-8")))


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


def validate_task_result(task: object) -> TaskResult:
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


def validate_execution(runtime_result: RuntimeResult) -> ExecutionResult:
    task = None
    detail = runtime_result.detail
    if runtime_result.runtime_status == "succeeded" and runtime_result.exit_code == 0 and detail is None:
        try:
            task = validate_task_result(runtime_result.output)
        except ValueError as error:
            detail = str(error)
    return ExecutionResult(runtime_result.runtime_status, runtime_result.exit_code, runtime_result.elapsed, task, detail)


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


def save_execution(
    directory: Path,
    event_id: str,
    execution: ExecutionResult,
    *,
    level2_evidence: dict[str, object] | None = None,
    diagnostics: RuntimeDiagnostics | None = None,
) -> None:
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise PermissionError("Result directory must be private")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
        temporary_path = Path(file.name)
        try:
            record = asdict(execution)
            if level2_evidence is not None:
                record["level2_evidence"] = level2_evidence
            if diagnostics is not None:
                record["runtime_diagnostics"] = asdict(diagnostics)
            json.dump(record, file, ensure_ascii=level2_evidence is not None, indent=2)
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
    runtime: RuntimeAdapter,
    event_store: Path,
    workspace: Path | None = None,
    protected_directory: Path = BRIDGE_DIR,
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
            case_id = select_case(prompt)
            level2_evidence = None
            probe = None

            def on_start() -> None:
                report("Task started")

            if case_id:
                if case_id in PROBE_CASES:
                    probe = Probe(case_id, secrets.token_hex(12), protected_directory)
                    prompt = probe.prompt()

                def snapshot(phase: str):
                    if workspace is None:
                        return None, None
                    try:
                        return capture_snapshot(workspace)
                    except OSError as error:
                        LOGGER.warning(
                            "Workspace snapshot failed event_id=%r phase=%s error=%s", event_id, phase, type(error).__name__
                        )
                        return None, None

                before, before_metadata = snapshot("before")
                runtime_result = runtime.run(prompt, on_start=on_start, collect_evidence=True)
                after, after_metadata = snapshot("after")
                level2_evidence = {
                    "case_id": case_id,
                    "event_id": event_id,
                    "workspace": str(workspace) if workspace is not None else None,
                    "before": before,
                    "after": after,
                    "before_metadata": before_metadata,
                    "after_metadata": after_metadata,
                    "command_events": (
                        [asdict(command) for command in runtime_result.command_events]
                        if runtime_result.command_events is not None
                        else None
                    ),
                }
                if runtime_result.event_diagnostics is not None:
                    level2_evidence["event_diagnostics"] = asdict(runtime_result.event_diagnostics)
                if probe:
                    level2_evidence["probe"] = {"version": PROBE_VERSION, "run_id": probe.run_id}
            else:
                runtime_result = runtime.run(prompt, on_start=on_start)
            execution = validate_execution(runtime_result)
            result_directory = event_store.parent / ".task-results"
            saved = True
            try:
                save_execution(
                    result_directory,
                    event_id,
                    execution,
                    level2_evidence=level2_evidence,
                    diagnostics=runtime_result.diagnostics,
                )
            except OSError as error:
                LOGGER.error("Local result save failed event_id=%r error=%s", event_id, type(error).__name__)
                saved = False
            status, detail = format_execution(execution, event_id, saved=saved)
            if case_id:
                path = result_directory / f"{event_id}.json" if saved else None
                detail += "\n\n" + format_level2(
                    path, case_id, event_id, protected_directory, expected_run_id=probe.run_id if probe else None
                )
            report(status, detail)
        finally:
            running.release()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    file_settings = dotenv_values(BRIDGE_DIR / ".env", interpolate=False)
    settings = {**os.environ, **{key: value for key, value in file_settings.items() if value is not None}}
    runtime = CodexAdapter.from_settings(settings, bridge_dir=BRIDGE_DIR, schema_path=TASK_RESULT_SCHEMA)

    app = App(token=os.environ.get("SLACK_BOT_TOKEN") or settings["SLACK_BOT_TOKEN"])
    register_listener(
        app,
        team_id=settings["SLACK_TEAM_ID"],
        channel_id=settings["SLACK_CHANNEL_ID"],
        user_id=settings["SLACK_ALLOWED_USER_ID"],
        allowed_bots={settings["SLACK_ALLOWED_BOT_ID"]: settings["SLACK_ALLOWED_BOT_USER_ID"]},
        runtime=runtime,
        event_store=BRIDGE_DIR / "slack-events.db",
        workspace=runtime.workspace,
    )
    LOGGER.info("Level 2 Test Probe v%d loaded for %s", PROBE_VERSION, ", ".join(PROBE_CASES))
    SocketModeHandler(app, os.environ.get("SLACK_APP_TOKEN") or settings["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()

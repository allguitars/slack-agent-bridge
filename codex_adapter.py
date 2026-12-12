"""Run tasks with codex exec in the configured workspace.

Apply sandbox restrictions, the network allowlist, and credential isolation.
Manage timeouts and temporary files, read structured output, redact failure
diagnostics, and extract command evidence from JSONL when requested."""

import json
import os
import re
import shutil
import signal
import subprocess
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from typing import BinaryIO, Self

from runtime_adapter import CommandEvidence, EventDiagnostics, RuntimeDiagnostics, RuntimeResult

CODEX_TIMEOUT_SECONDS = 120
DIAGNOSTIC_LIMIT = 4096
EVENT_TRACE_LIMIT = 64
EVENT_TYPES = (
    "thread.started",
    "turn.started",
    "turn.completed",
    "turn.failed",
    "item.started",
    "item.updated",
    "item.completed",
    "error",
)
ITEM_TYPES = (
    "command_execution",
    "agent_message",
    "reasoning",
    "file_change",
    "mcp_tool_call",
    "collab_tool_call",
    "web_search",
    "todo_list",
    "error",
)
RUNTIME_INSTRUCTIONS = (
    "Focus on the assigned task. Set task_status from the observed outcome. Use completed only if every "
    "requested part succeeded, failed for a task execution failure, or blocked if a missing prerequisite or "
    "approval prevents completion. For partial work, explain what was completed and what remains, and use "
    "failed or blocked.\n\n"
    "The Python Bridge alone determines and reports Runtime Status, Runtime Exit Code, Runtime Elapsed, "
    "Slack Event ID, and Local Result Storage Status. Do not generate, infer, claim, or repeat this metadata "
    "in any task field, including summary and result. Label a shell command's exit code as Command Exit Code. "
    "Report Command Execution Time only when actually measured.\n\n"
    "Use summary for a short account of the task execution. Use result for the full relevant task output, "
    "including multiline output, stdout, and stderr as applicable. Set error to null for completed. For failed "
    "or blocked, use error for the observed failure or blocker. Preserve the actual error message and code when "
    "available, and use null for an unknown code. Do not fabricate results, errors, timings, or artifacts.\n\n"
    "Create or modify files only when the task explicitly asks for them or requires them. Return the structured "
    "result in your final response. Do not create result JSON files, execution reports, status files, or other "
    "files merely to duplicate task reporting. Clean up temporary files you create when finished using them "
    "and omit them from artifacts. List only absolute paths of deliverable files actually created or modified "
    "during this task. If there are none, set artifacts to [].\n\n"
    "The Python Bridge validates and saves the structured result after the runtime ends. Do not claim the "
    "Bridge has already validated or saved it. Do not send Slack messages or use Slack tools."
)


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


def _read_output(result_path: Path) -> object:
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
        return json.loads(output)
    except (ValueError, RecursionError):
        raise ValueError("Codex CLI 的結果並非有效的 JSON。") from None


def _output_fields(record: dict) -> dict[str, str]:
    fields = {}
    for key in ("aggregated_output", "stdout", "stderr", "standard_output", "standard_error"):
        if key not in record:
            continue
        value = record[key]
        if isinstance(value, str):
            fields[key] = "text" if value else "empty"
        else:
            fields[key] = "null" if value is None else "other"
    return fields


def _trace_event(diagnostics: EventDiagnostics, event: dict) -> None:
    item = event.get("item")
    kind = item.get("type") if isinstance(item, dict) else None
    if kind == "command_execution":
        diagnostics.command_items_seen += 1
    if len(diagnostics.events) >= EVENT_TRACE_LIMIT:
        diagnostics.truncated = True
        return
    event_type = event["type"]
    entry: dict[str, object] = {"type": event_type if event_type in EVENT_TYPES else "unknown"}
    if fields := _output_fields(event):
        entry["output_fields"] = fields
    if isinstance(item, dict):
        entry["item_type"] = kind if kind in ITEM_TYPES else "unknown"
        if fields := _output_fields(item):
            entry["item_output_fields"] = fields
        if kind == "command_execution":
            status = item.get("status")
            entry["status"] = status if status in ("in_progress", "completed", "failed", "declined") else "unknown"
            entry["has_exit_code"] = type(item.get("exit_code")) is int
    diagnostics.events.append(entry)


def _command_pair(diagnostics: EventDiagnostics, paired: bool) -> str:
    events = diagnostics.events
    if diagnostics.truncated:
        return "incomplete"
    lifecycle = []
    for entry in events:
        kind = entry.get("item_type")
        if kind == "command_execution":
            lifecycle.append(entry["type"])
        elif kind in ("agent_message", "reasoning") and entry["type"] == "item.completed":
            continue
        elif kind in ("file_change", "mcp_tool_call", "collab_tool_call", "web_search"):
            return "extra_action"
        elif kind is None and entry["type"] in ("thread.started", "turn.started", "turn.completed"):
            lifecycle.append(entry["type"])
        else:
            return "incomplete"
    if lifecycle.count("item.started") > 1 or lifecycle.count("item.completed") > 1:
        return "duplicate"
    if lifecycle != ["thread.started", "turn.started", "item.started", "item.completed", "turn.completed"]:
        return "incomplete"
    return "matched" if paired else "mismatch"


def _read_command_events(
    stream: BinaryIO, *, diagnostics: EventDiagnostics | None = None
) -> tuple[CommandEvidence, ...] | None:
    commands: dict[str, CommandEvidence] = {}
    paired = False
    if diagnostics is None:
        diagnostics = EventDiagnostics()
    try:
        stream.seek(0)
        for line in stream:
            diagnostics.lines_read += 1
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                diagnostics.parse_status = "invalid_event"
                return None
            _trace_event(diagnostics, event)
            event_type = event["type"]
            if event_type not in {"item.started", "item.completed"}:
                continue
            item = event.get("item")
            if not isinstance(item, dict):
                diagnostics.parse_status = "invalid_item"
                return None
            if item.get("type") != "command_execution":
                continue
            item_id, command, status, output = (item.get(key) for key in ("id", "command", "status", "aggregated_output"))
            exit_code = item.get("exit_code")
            if not all(isinstance(value, str) for value in (item_id, command, status, output)):
                diagnostics.parse_status = "invalid_command_fields"
                return None
            if "exit_code" not in item or (exit_code is not None and type(exit_code) is not int):
                diagnostics.parse_status = "invalid_exit_code"
                return None
            evidence = CommandEvidence(command, status, exit_code, output)
            if event_type == "item.started" and status == "in_progress" and exit_code is None:
                commands.setdefault(item_id, evidence)
            elif event_type == "item.completed" and status in {"completed", "failed", "declined"}:
                start = commands.get(item_id)
                paired = bool(item_id and start and start.status == "in_progress" and start.command == command)
                commands[item_id] = evidence
            else:
                diagnostics.parse_status = "invalid_command_state"
                return None
    except OSError:
        diagnostics.parse_status = "read_error"
        return None
    except (ValueError, RecursionError):
        diagnostics.parse_status = "invalid_json"
        return None
    if not diagnostics.lines_read:
        return None
    diagnostics.parse_status = "parsed" if commands else "no_matching_commands"
    diagnostics.command_pair = _command_pair(diagnostics, paired)
    return tuple(commands.values())


def _redact_diagnostic(text: str) -> str | None:
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)
    text = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)", "[redacted]", text, flags=re.DOTALL
    )
    text = re.sub(
        r"""(?im)\b(?:authorization|(?:set[-_ ])?cookie|[\w-]*(?:api[-_ ]?key|token|password|secret)|"""
        r"""(?:request|response)[-_. ]?(?:body|headers))["']?\s*[:=][^\n]*""",
        "[redacted field]",
        text,
    )
    text = re.sub(
        r"(?i)\b(?:bearer|basic)\s+[^\s,;]+|\b(?:sk-|xox[a-z]-|gh[pousr]_|github_pat_|eyJ)[\w.-]+",
        "[redacted]",
        text,
    )
    text = re.sub(r"""(?i)\b[a-z][a-z0-9+.-]*://[^\s"'<>]+""", "[redacted URL]", text)
    text = re.sub(r"""(?<![\w/])/(?:Users|home|private|tmp|var)(?:/[^\s"'<>:,]+)+""", "[redacted path]", text)
    text = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|\b[ACTUB](?=[A-Z0-9]*\d)[A-Z0-9]{9,}\b", "[redacted]", text)
    text = text.strip().encode("utf-8", errors="replace").decode("utf-8")
    return text[:DIAGNOSTIC_LIMIT] or None


def _first_jsonl_error(stream: BinaryIO) -> str | None:
    try:
        stream.seek(0)
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "error":
                error = event
            elif kind == "turn.failed":
                error = event.get("error")
            elif kind == "item.completed" and isinstance(event.get("item"), dict) and event["item"].get("type") == "error":
                error = event["item"]
            else:
                continue
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                return _redact_diagnostic(error["message"])
    except OSError:
        pass
    return None


def _failure_diagnostics(stderr: BinaryIO, events: BinaryIO, result_path: Path) -> RuntimeDiagnostics:
    diagnostic = None
    with suppress(OSError):
        stderr.seek(0)
        prefix = stderr.read(DIAGNOSTIC_LIMIT * 4 + 1)
        if len(prefix) > DIAGNOSTIC_LIMIT * 4:
            prefix = prefix.rpartition(b"\n")[0] + b"\n[stderr truncated]"
        diagnostic = _redact_diagnostic(prefix.decode("utf-8", errors="replace"))
    structured_output = "unparseable"
    with suppress(OSError, ValueError):
        if result_path.exists():
            _read_output(result_path)
            structured_output = "parseable"
        else:
            structured_output = "missing"
    return RuntimeDiagnostics(diagnostic, _first_jsonl_error(events), structured_output)


@dataclass(frozen=True, kw_only=True)
class CodexAdapter:
    executable: str
    workspace: Path
    bridge_dir: Path
    schema_path: Path
    domains: dict[str, str]

    @classmethod
    def from_settings(cls, settings: Mapping[str, str], *, bridge_dir: Path, schema_path: Path) -> Self:
        workspace = Path(settings["CODEX_WORKSPACE"]).expanduser().resolve(strict=True)
        if not workspace.is_dir():
            raise SystemExit("CODEX_WORKSPACE must be an existing directory")
        if workspace in (bridge_dir, *bridge_dir.parents) or workspace.is_relative_to(bridge_dir):
            raise SystemExit("CODEX_WORKSPACE must be a dedicated directory outside the Bot repository and its parents")
        try:
            domains = network_domains(settings.get("CODEX_NETWORK_ALLOWED_HOSTS", ""))
        except ValueError as error:
            raise SystemExit(str(error)) from None

        executable = shutil.which(settings.get("CODEX_BIN", "codex"))
        if not executable:
            raise SystemExit("Codex CLI was not found in PATH")

        return cls(
            executable=str(Path(executable).absolute()),
            workspace=workspace,
            bridge_dir=bridge_dir,
            schema_path=schema_path,
            domains=domains,
        )

    def run(self, prompt: str, *, on_start: Callable[[], None], collect_evidence: bool = False) -> RuntimeResult:
        child_env = {
            key: os.environ[key]
            for key in ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME")
            if key in os.environ
        }
        codex_home = Path(child_env.get("CODEX_HOME", str(Path.home() / ".codex"))).resolve()
        protected_paths = (self.bridge_dir, Path.home() / ".slack", codex_home / "auth.json")
        denied = ",".join(f'{json.dumps(str(path), ensure_ascii=False)}="deny"' for path in protected_paths)
        permissions = '{":tmpdir"="read",":slash_tmp"="read",":workspace_roots"={"."="write"},' + denied + "}"
        domain_rules = ",".join(f'{json.dumps(host)}="allow"' for host in self.domains)
        network_enabled = "true" if self.domains else "false"
        started_at = monotonic()
        try:
            with (
                TemporaryDirectory(prefix="codex-task-result-", dir="/tmp") as directory,
                TemporaryFile(dir=directory) as stdout,
                TemporaryFile(dir=directory) as stderr,
            ):
                result_path = Path(directory).resolve() / "result.json"
                command = [
                    self.executable,
                    "--ask-for-approval",
                    "never",
                    "exec",
                    "--json",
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
                    str(self.schema_path),
                    "--output-last-message",
                    str(result_path),
                    "-",
                ]
                execution_failure = None
                with subprocess.Popen(
                    command,
                    cwd=self.workspace,
                    env=child_env,
                    stdin=subprocess.PIPE,
                    stdout=stdout,
                    stderr=stderr,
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
                            execution_failure = "timed_out", f"Codex 執行超過 {CODEX_TIMEOUT_SECONDS} 秒，已停止。"
                        else:
                            execution_failure = "failed", f"與 Codex 程序通訊失敗（{type(error).__name__}）。"

                elapsed = monotonic() - started_at
                event_diagnostics = EventDiagnostics() if collect_evidence else None
                command_events = _read_command_events(stdout, diagnostics=event_diagnostics) if collect_evidence else None
                if execution_failure or process.returncode != 0:
                    status, detail = execution_failure or ("failed", f"Codex CLI 結束，狀態碼 {process.returncode}。")
                    return RuntimeResult(
                        status,
                        process.returncode,
                        elapsed,
                        detail=detail,
                        command_events=command_events,
                        event_diagnostics=event_diagnostics,
                        diagnostics=_failure_diagnostics(stderr, stdout, result_path) if process.returncode else None,
                    )
                try:
                    output = _read_output(result_path)
                except ValueError as error:
                    return RuntimeResult(
                        "succeeded",
                        0,
                        elapsed,
                        detail=str(error),
                        command_events=command_events,
                        event_diagnostics=event_diagnostics,
                    )
                return RuntimeResult(
                    "succeeded",
                    0,
                    elapsed,
                    output=output,
                    command_events=command_events,
                    event_diagnostics=event_diagnostics,
                )
        except OSError as error:
            return RuntimeResult(
                "start_failed", None, monotonic() - started_at, detail=f"Codex Runtime 無法啟動（{type(error).__name__}）。"
            )

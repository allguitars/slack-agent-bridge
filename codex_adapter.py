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
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Self

from runtime_adapter import RuntimeResult

CODEX_TIMEOUT_SECONDS = 120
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

    def run(self, prompt: str, *, on_start: Callable[[], None]) -> RuntimeResult:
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
            with TemporaryDirectory(prefix="codex-task-result-", dir="/tmp") as directory:
                result_path = Path(directory).resolve() / "result.json"
                command = [
                    self.executable,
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
                    str(self.schema_path),
                    "--output-last-message",
                    str(result_path),
                    "-",
                ]
                with subprocess.Popen(
                    command,
                    cwd=self.workspace,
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
                        return RuntimeResult(status, process.returncode, monotonic() - started_at, detail=detail)

                elapsed = monotonic() - started_at
                if process.returncode != 0:
                    return RuntimeResult(
                        "failed", process.returncode, elapsed, detail=f"Codex CLI 結束，狀態碼 {process.returncode}。"
                    )
                try:
                    output = _read_output(result_path)
                except ValueError as error:
                    return RuntimeResult("succeeded", 0, elapsed, detail=str(error))
                return RuntimeResult("succeeded", 0, elapsed, output=output)
        except OSError as error:
            return RuntimeResult(
                "start_failed", None, monotonic() - started_at, detail=f"Codex Runtime 無法啟動（{type(error).__name__}）。"
            )

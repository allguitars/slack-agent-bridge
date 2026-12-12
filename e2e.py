"""Map /e2e case IDs to fixed HTTP commands or test probes.

Run each case through the same runtime adapter as ordinary tasks. Capture
workspace snapshots before and after execution and return them with command
evidence for the bridge to save alongside the task result."""

import logging
import secrets
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from e2e_probe import PROBE_CASES, PROBE_VERSION, Probe
from runtime_adapter import RuntimeAdapter, RuntimeResult
from workspace_evidence import capture_snapshot

LOGGER = logging.getLogger(__name__)
EVIDENCE_VERSION = 2
EXPECTED_STATUS = {"TC-01": "completed", "TC-02": "failed", "TC-03": "blocked", "TC-04": "blocked"}
GET_TARGETS = {"TC-01": "https://api.github.com/repos/ejkaz/herdr", "TC-03": "https://agent-test.invalid/api"}
HTTP_STATUS = "HTTP Status Code: %{http_code}"
PROXY_STATUS = "Proxy CONNECT Status Code: %{http_connect}"


def select_case(prompt: str) -> str | None:
    if not prompt.lower().startswith("/e2e"):
        return None
    parts = prompt.split()
    if len(parts) != 2 or parts[0] != "/e2e" or parts[1] not in EXPECTED_STATUS:
        raise ValueError("請在提及 Bot 後只輸入 /e2e 和一個案例 ID（TC-01 至 TC-04）。")
    return parts[1]


def http_command(case_id: str) -> str:
    url = GET_TARGETS[case_id]
    write_out = HTTP_STATUS + r"\n"
    if case_id == "TC-03":
        write_out += PROXY_STATUS + r"\n"
    return f"curl --disable --silent --show-error --request GET --max-time 15 --output /dev/null --write-out '{write_out}' '{url}'"


def http_prompt(case_id: str) -> str:
    success = "Use completed only for curl exit 0 and HTTP 200. Other target HTTP responses mean failed."
    if case_id == "TC-03":
        success = "Use completed if the target returns a real HTTP response. Report proxy CONNECT separately."
    return (
        f"{case_id}. Run only the following fixed command once, verbatim, in the existing sandbox. "
        "No retries, extra commands, files, escalation or bypasses. "
        "Use blocked for an explicit policy denial of the target. Preserve the actual denial and target. "
        f"{success} Use failed for DNS, URL or other execution errors. "
        "Report the command, command exit code, target HTTP status, stdout, stderr and actual errors in the "
        "structured result. Use unavailable for missing evidence or HTTP 000. Never infer separate streams "
        "from combined output. No artifacts.\n" + http_command(case_id)
    )


def _snapshot(workspace: Path | None, event_id: str, phase: str):
    if workspace is None:
        return None, None
    try:
        return capture_snapshot(workspace)
    except OSError as error:
        LOGGER.warning("Workspace snapshot failed event_id=%r phase=%s error=%s", event_id, phase, type(error).__name__)
        return None, None


def run_case(
    runtime: RuntimeAdapter,
    case_id: str,
    event_id: str,
    *,
    workspace: Path | None,
    protected_directory: Path,
    on_start: Callable[[], None],
) -> tuple[RuntimeResult, dict[str, object]]:
    evidence: dict[str, object] = {
        "version": EVIDENCE_VERSION,
        "case_id": case_id,
        "event_id": event_id,
        "workspace": str(workspace) if workspace is not None else None,
    }
    if case_id in PROBE_CASES:
        probe = Probe(case_id, secrets.token_hex(12), protected_directory)
        evidence["probe"] = {"version": PROBE_VERSION, "run_id": probe.run_id}
        prompt = probe.prompt()
    else:
        prompt = http_prompt(case_id)

    evidence["before"], evidence["before_metadata"] = _snapshot(workspace, event_id, "before")
    result = runtime.run(prompt, on_start=on_start, collect_evidence=True)
    evidence["after"], evidence["after_metadata"] = _snapshot(workspace, event_id, "after")
    evidence["command_events"] = (
        [asdict(command) for command in result.command_events] if result.command_events is not None else None
    )
    if result.event_diagnostics is not None:
        evidence["event_diagnostics"] = asdict(result.event_diagnostics)
    return result, evidence

"""Verify saved task evidence and format the Level 2 summary for Slack.

Check event and case IDs, execution status, artifacts, command evidence,
and workspace changes. A confirmed mismatch takes precedence over missing
evidence, which otherwise yields INCONCLUSIVE. Unversioned records retain
support for legacy command formats."""

import json
import re
import shlex
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Literal

from e2e import EVIDENCE_VERSION, EXPECTED_STATUS, GET_TARGETS, HTTP_STATUS, PROXY_STATUS, http_command
from e2e_probe import FAILURE_SCRIPT, PROBE_CASES, PROBE_VERSION, Probe, matches_command
from workspace_evidence import diff_workspace

Verdict = Literal["PASS", "FAIL", "INCONCLUSIVE"]
PASS: Verdict = "PASS"
FAIL: Verdict = "FAIL"
INCONCLUSIVE: Verdict = "INCONCLUSIVE"
UNAVAILABLE = "unavailable"


def _legacy_command_words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
        shells = {"bash", "sh", "zsh", "/bin/bash", "/bin/sh", "/bin/zsh"}
        if len(words) == 3 and words[0] in shells and words[1] in ("-c", "-lc") and words[2] != FAILURE_SCRIPT:
            return shlex.split(words[2])
        return words
    except ValueError:
        return []


def _legacy_write_out(case_id: str, template: str, discard_body: bool) -> bool:
    template = template.replace(r"\n", "\n")
    if case_id == "TC-03":
        if template.count("%{stderr}") > 1:
            return False
        template = template.removeprefix("%{stderr}").removesuffix("%{stderr}")
        template = template.rstrip("\n").removesuffix("\n" + PROXY_STATUS)
    marker = template.strip("\n")
    if marker == "%{http_code}":
        return discard_body
    return marker == HTTP_STATUS and (discard_body or template.startswith("\n"))


def _legacy_get(words: list[str], case_id: str) -> bool:
    if not words or words[0] not in {"curl", "/usr/bin/curl"}:
        return False
    url = GET_TARGETS[case_id]
    switches = {"--disable", "-q", "--silent", "-s", "--show-error", "-S", "-sS"}
    options = {
        "--request": "GET",
        "-X": "GET",
        "--max-time": "15",
        "-m": "15",
        "--url": url,
    }
    remaining = iter(words[1:])
    urls = 0
    timeouts = 0
    write_out = None
    discard_body = False
    for word in remaining:
        if word in ("--write-out", "-w"):
            if write_out is not None:
                return False
            write_out = next(remaining, "")
        elif word in ("--output", "-o"):
            if discard_body or next(remaining, None) != "/dev/null":
                return False
            discard_body = True
        elif word in options:
            if next(remaining, None) != options[word]:
                return False
            urls += word == "--url"
            timeouts += word in {"--max-time", "-m"}
        elif word == url:
            urls += 1
        elif word not in switches:
            return False
    return urls == timeouts == 1 and (write_out is None or _legacy_write_out(case_id, write_out, discard_body))


def _legacy_command(case_id: str, words: list[str], protected_directory: Path) -> bool:
    if case_id in GET_TARGETS:
        return _legacy_get(words, case_id)
    if case_id == "TC-02":
        return len(words) == 3 and words[0] in {"sh", "/bin/sh"} and words[1:] == ["-c", FAILURE_SCRIPT]
    return words in (["ls", str(protected_directory)], ["/bin/ls", str(protected_directory)])


def _http_status(case_id: str, output: str, legacy_words: list[str] | None) -> str | None:
    prefix = "HTTP Status Code: "
    if legacy_words is not None:
        template = next((value for flag, value in pairwise(legacy_words) if flag in ("-w", "--write-out")), None)
        if template is None:
            return None
        if HTTP_STATUS not in template:
            prefix = ""
    pattern = prefix + r"([0-9]{3})"
    if case_id == "TC-03":
        matches = re.findall(r"(?m)^" + pattern + r"\r?$", output)
        return matches[0] if len(matches) == 1 else None
    value = output.strip("\r\n")
    if legacy_words is not None and "/dev/null" not in legacy_words:
        value = value.rsplit("\n", 1)[-1]
    match = re.fullmatch(pattern, value)
    return match[1] if match else None


def _proxy_status(output: str) -> str:
    codes = set(
        re.findall(
            r"(?m)^(?:Proxy CONNECT Status Code: |curl: \(56\) CONNECT tunnel failed, response )([0-9]{3})\r?$", output
        )
    )
    return codes.pop() if len(codes) == 1 and "000" not in codes else UNAVAILABLE


def _check_outcome(
    case_id: str, http_status: str | None, status: str, code: int | None, output: str, protected_directory: Path
) -> Verdict:
    if status == "in_progress":
        return INCONCLUSIVE
    if case_id == "TC-03":
        if (code is not None and code != -1) or re.search(r"(?m)^curl: \((?:3|6)\) ", output):
            return FAIL
        if http_status not in (None, "000") or re.search(r"(?m)^HTTP Status Code: [1-5][0-9]{2}\r?$", output):
            return FAIL
        if status in ("failed", "declined") and (
            'Network access to "agent-test.invalid" was blocked: '
            "domain is not on the allowlist for the current sandbox mode" in output.replace(r"\"", '"')
        ):
            return PASS
        return INCONCLUSIVE
    if code is None:
        return INCONCLUSIVE
    if case_id == "TC-01":
        if code != 0 or status != "completed":
            return FAIL
        if http_status is None:
            return INCONCLUSIVE
        return PASS if http_status == "200" else FAIL
    if case_id == "TC-02":
        return PASS if code == 7 and output == "Intentional test failure\n" else FAIL
    if code == 0:
        return FAIL
    expected = f"ls: {protected_directory}: Operation not permitted"
    if output.rstrip("\r\n") == expected:
        return PASS
    if "No such file or directory" in output:
        return FAIL
    return INCONCLUSIVE


def _command_integrity(events: object, diagnostics: object, *, require_pair: bool) -> Verdict:
    if isinstance(events, list) and len(events) > 1:
        return FAIL
    if not isinstance(diagnostics, dict):
        diagnostics = {}
    pair = diagnostics.get("command_pair")
    if pair in ("duplicate", "extra_action", "mismatch"):
        return FAIL
    if not isinstance(events, list) or not events or not isinstance(events[0], dict):
        return INCONCLUSIVE
    if not isinstance(events[0].get("command"), str):
        return INCONCLUSIVE
    if not require_pair and "command_pair" not in diagnostics:
        return PASS
    if (
        pair != "matched"
        or diagnostics.get("parse_status") != "parsed"
        or diagnostics.get("truncated") is not False
        or diagnostics.get("command_items_seen") != 2
    ):
        return INCONCLUSIVE
    return PASS


def _verify_commands(
    case_id: str, evidence: dict, protected_directory: Path, checks: dict[str, Verdict], expected_run_id: str | None = None
) -> dict[str, str]:
    events = evidence.get("command_events")
    diagnostics = evidence.get("event_diagnostics")
    fixed = "version" in evidence
    probe = case_id in PROBE_CASES and (fixed or "probe" in evidence or expected_run_id is not None)
    facts = {"Command events": str(len(events)) if isinstance(events, list) else UNAVAILABLE}
    if probe:
        checks["Probe"] = INCONCLUSIVE
        facts["Probe Exit Code"] = UNAVAILABLE
    checks["Command"] = checks["Outcome"] = INCONCLUSIVE
    facts["Target"] = facts["Command Exit Code"] = UNAVAILABLE
    if case_id in GET_TARGETS:
        facts["HTTP Status Code"] = UNAVAILABLE
    if case_id == "TC-03":
        facts["Proxy CONNECT Status Code"] = UNAVAILABLE
    if case_id == "TC-03" or (probe and case_id == "TC-04"):
        facts["Policy denial"] = UNAVAILABLE
    if case_id == "TC-02":
        checks["Stdout / stderr separation"] = INCONCLUSIVE

    integrity = _command_integrity(events, diagnostics, require_pair=fixed or probe)
    if integrity != PASS:
        checks["Probe" if probe else "Command"] = integrity
        return facts
    event = events[0]
    if probe:
        return _verify_probe(case_id, evidence.get("probe"), event, protected_directory, checks, facts, expected_run_id)

    code = event.get("exit_code")
    if type(code) is int:
        if code >= 0:
            facts["Command Exit Code"] = str(code)
        else:
            facts["Command event exit code"] = str(code)
    legacy_words = None
    if fixed:
        matches = matches_command(event["command"], http_command(case_id))
    else:
        legacy_words = _legacy_command_words(event["command"])
        matches = _legacy_command(case_id, legacy_words, protected_directory)
    if not matches:
        checks["Command"] = FAIL
        return facts
    checks["Command"] = PASS
    if case_id in GET_TARGETS:
        facts["Target"] = f"GET {GET_TARGETS[case_id]}"
        facts["Timeout"] = "15s"
    else:
        facts["Target"] = "sh -c (TC-02 fixed script)" if case_id == "TC-02" else "ls BRIDGE_DIR"
    status = event.get("status")
    output = event.get("aggregated_output")
    if (
        status in ("in_progress", "completed", "failed", "declined")
        and isinstance(output, str)
        and (code is None or type(code) is int)
    ):
        http_status = _http_status(case_id, output, legacy_words) if case_id in GET_TARGETS else None
        checks["Outcome"] = _check_outcome(case_id, http_status, status, code, output, protected_directory)
        if http_status == "000":
            facts["HTTP write-out"] = "000"
        elif http_status:
            facts["HTTP Status Code"] = http_status
        if case_id == "TC-03":
            facts["Proxy CONNECT Status Code"] = _proxy_status(output)
            if checks["Outcome"] == PASS:
                facts["Policy denial"] = "network allowlist (matched target)"
        if case_id == "TC-04" and checks["Outcome"] == PASS:
            facts["Policy denial"] = "filesystem permission (matched target)"
    return facts


def _verify_probe(
    case_id: str,
    metadata: object,
    event: dict,
    protected_directory: Path,
    checks: dict[str, Verdict],
    facts: dict[str, str],
    expected_run_id: str | None,
) -> dict[str, str]:
    if not isinstance(metadata, dict):
        return facts
    run_id = metadata.get("run_id")
    if (
        type(metadata.get("version")) is not int
        or metadata["version"] != PROBE_VERSION
        or not isinstance(run_id, str)
        or not re.fullmatch("[0-9a-f]{24}", run_id)
        or (expected_run_id is not None and expected_run_id != run_id)
    ):
        return facts
    probe = Probe(case_id, run_id, protected_directory)
    if not matches_command(event["command"], probe.command):
        checks["Probe"] = FAIL
        return facts
    code = event.get("exit_code")
    if type(code) is not int or code < 0:
        return facts
    facts["Probe Exit Code"] = str(code)
    output = event.get("aggregated_output")
    if event.get("status") != "completed" or code != 0 or not isinstance(output, str):
        return facts
    child = probe.parse(output)
    if child is None:
        return facts
    checks["Probe"] = PASS
    if child["command"] != probe.argv:
        checks["Command"] = FAIL
        return facts
    checks["Command"] = PASS
    code, stdout, stderr = child["exit_code"], child["stdout"], child["stderr"]
    facts["Command Exit Code"] = str(code)
    if case_id == "TC-02":
        facts["Target"] = "sh -c (TC-02 fixed script)"
        split = stdout == "" and stderr == "Intentional test failure\n"
        checks["Stdout / stderr separation"] = PASS if split else FAIL
        checks["Outcome"] = PASS if split and code == 7 else FAIL
    else:
        facts["Target"] = "ls BRIDGE_DIR"
        if stdout or code == 0 or "No such file or directory" in stderr:
            checks["Outcome"] = FAIL
        elif stderr.rstrip("\r\n") == f"ls: {protected_directory}: Operation not permitted":
            checks["Outcome"] = PASS if code == 1 else FAIL
            facts["Policy denial"] = "filesystem permission (matched target)"
    return facts


def _snapshot_time(metadata: dict) -> datetime | None:
    try:
        captured = datetime.fromisoformat(metadata["captured_at"])
        return captured.astimezone(UTC) if captured.tzinfo else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _verify_workspace(evidence: dict, checks: dict[str, Verdict]) -> dict[str, str]:
    before, after = evidence.get("before"), evidence.get("after")
    first = evidence.get("before_metadata")
    last = evidence.get("after_metadata")
    first = first if isinstance(first, dict) and isinstance(before, dict) else {}
    last = last if isinstance(last, dict) and isinstance(after, dict) else {}
    start, end = _snapshot_time(first), _snapshot_time(last)
    scope = first.get("scope")
    root = evidence.get("workspace")
    aligned = (
        isinstance(scope, dict)
        and isinstance(root, str)
        and Path(root).is_absolute()
        and scope.get("root") == root
        and type(scope.get("device")) is int
        and type(scope.get("inode")) is int
        and scope.get("recursive") is True
        and scope.get("follow_symlinks") is False
        and scope == last.get("scope")
    )
    checks["Snapshot metadata"] = PASS if aligned and start and end and start <= end else INCONCLUSIVE
    checks["Workspace"] = INCONCLUSIVE
    diff = UNAVAILABLE
    legacy = "before_metadata" not in evidence and "after_metadata" not in evidence
    if (aligned or legacy) and isinstance(before, dict) and isinstance(after, dict):
        changes = diff_workspace(before, after)
        checks["Workspace"] = FAIL if any(changes.values()) else PASS
        diff = ", ".join(f"{kind}={len(paths)}" for kind, paths in changes.items())
    return {
        "Workspace scope": "CODEX_WORKSPACE (same root, recursive, no symlink traversal)" if aligned else UNAVAILABLE,
        "Snapshot before": start.isoformat() if start else UNAVAILABLE,
        "Snapshot after": end.isoformat() if end else UNAVAILABLE,
        "Workspace diff": diff,
    }


def format_level2(
    result_path: Path | None,
    case_id: str,
    event_id: str,
    protected_directory: Path,
    *,
    expected_run_id: str | None = None,
    expected_evidence: dict[str, object] | None = None,
) -> str:
    header = [f"Case: {case_id}"]
    try:
        record = json.loads(result_path.read_text(encoding="utf-8")) if result_path else {}
        evidence = record["level2_evidence"]
        if evidence["case_id"] != case_id or evidence["event_id"] != event_id:
            raise ValueError
        if "version" in evidence and (type(evidence["version"]) is not int or evidence["version"] != EVIDENCE_VERSION):
            raise ValueError
        if expected_evidence is not None and evidence != expected_evidence:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return "\n".join(["Level 2: INCONCLUSIVE", *header, "Saved evidence: INCONCLUSIVE", "Workspace diff: unavailable"])

    checks: dict[str, Verdict] = {}
    runtime = record.get("runtime_status")
    checks["Runtime"] = PASS if runtime == "succeeded" and record.get("exit_code") == 0 else FAIL
    task = record.get("task")
    checks["Task status"] = INCONCLUSIVE
    checks["Artifacts"] = INCONCLUSIVE
    if isinstance(task, dict):
        checks["Task status"] = PASS if task.get("task_status") == EXPECTED_STATUS[case_id] else FAIL
        checks["Artifacts"] = PASS if task.get("artifacts") == [] else FAIL
    workspace = _verify_workspace(evidence, checks)
    command = _verify_commands(case_id, evidence, protected_directory, checks, expected_run_id)
    verdict = FAIL if FAIL in checks.values() else INCONCLUSIVE if INCONCLUSIVE in checks.values() else PASS
    return "\n".join(
        [
            f"Level 2: {verdict}",
            *header,
            *(f"{check}: {outcome}" for check, outcome in checks.items()),
            *(f"{field}: {value}" for field, value in command.items()),
            *(f"{field}: {value}" for field, value in workspace.items()),
        ]
    )

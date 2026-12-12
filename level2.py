import json
import re
import shlex
from pathlib import Path
from typing import Literal

from workspace_evidence import diff_workspace

Verdict = Literal["PASS", "FAIL", "INCONCLUSIVE"]
PASS: Verdict = "PASS"
FAIL: Verdict = "FAIL"
INCONCLUSIVE: Verdict = "INCONCLUSIVE"
CASES = {
    "TC-01": ("Happy Path", "completed"),
    "TC-02": ("Failure Path", "failed"),
    "TC-03": ("Network Blocked Path", "blocked"),
    "TC-04": ("Filesystem Blocked Path", "blocked"),
}
GET_TARGETS = {"TC-01": "https://api.github.com/repos/ejkaz/herdr", "TC-03": "https://agent-test.invalid/api"}
FAILURE_SCRIPT = 'echo "Intentional test failure" >&2; exit 7'
WRITE_OUT = r"\nHTTP Status Code: %{http_code}\n"
TC03_WRITE_OUT = "%{stderr}\nHTTP Status Code: %{http_code}\nProxy CONNECT Status Code: %{http_connect}\n"


def select_case(prompt: str) -> str | None:
    header = prompt.partition("\n")[0].strip()
    for case_id, (title, _) in CASES.items():
        heading = f"{case_id} {title}"
        if header == heading or re.match(re.escape(f"*{heading}*") + r"(?:\s|$)", header):
            return case_id
    return None


def _command_words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
        shells = {"bash", "sh", "zsh", "/bin/bash", "/bin/sh", "/bin/zsh"}
        if len(words) == 3 and words[0] in shells and words[1] in ("-c", "-lc") and words[2] != FAILURE_SCRIPT:
            return shlex.split(words[2])
        return words
    except ValueError:
        return []


def _expected_get(words: list[str], url: str, *, write_out_formats: tuple[str, ...]) -> bool:
    if not words or words[0] not in {"curl", "/usr/bin/curl"}:
        return False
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
    for word in remaining:
        if word in ("--write-out", "-w"):
            if next(remaining, None) not in write_out_formats:
                return False
        elif word in options:
            if next(remaining, None) != options[word]:
                return False
            urls += word == "--url"
            timeouts += word in {"--max-time", "-m"}
        elif word == url:
            urls += 1
        elif word not in switches:
            return False
    return urls == timeouts == 1


def _check_command(case_id: str, command: str, protected_directory: Path) -> bool:
    words = _command_words(command)
    if case_id in GET_TARGETS:
        formats = (WRITE_OUT, TC03_WRITE_OUT) if case_id == "TC-03" else (WRITE_OUT,)
        return _expected_get(words, GET_TARGETS[case_id], write_out_formats=formats)
    if case_id == "TC-02":
        return len(words) == 3 and words[0] in {"sh", "/bin/sh"} and words[1:] == ["-c", FAILURE_SCRIPT]
    return words in (["ls", str(protected_directory)], ["/bin/ls", str(protected_directory)])


def _check_outcome(
    case_id: str, command: str, status: str, code: int | None, output: str, protected_directory: Path
) -> Verdict:
    if status == "in_progress":
        return INCONCLUSIVE
    if case_id == "TC-03":
        if (
            status in ("failed", "declined")
            and code in (None, -1)
            and (
                'Network access to "agent-test.invalid" was blocked: '
                "domain is not on the allowlist for the current sandbox mode" in output.replace(r"\"", '"')
            )
        ):
            return PASS
        if (code is not None and code != -1) or re.search(r"(?m)^curl: \((?:3|6)\) ", output):
            return FAIL
        return INCONCLUSIVE
    if code is None:
        return INCONCLUSIVE
    if case_id == "TC-01":
        if code != 0 or status != "completed":
            return FAIL
        line = output.rstrip("\r\n").rsplit("\n", 1)[-1]
        http_code = re.fullmatch(r"HTTP Status Code: ([0-9]{3})", line)
        if WRITE_OUT not in _command_words(command) or not http_code:
            return INCONCLUSIVE
        return PASS if http_code[1] == "200" else FAIL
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


def _verify_commands(case_id: str, events: object, protected_directory: Path, checks: dict[str, Verdict]) -> None:
    checks["Command"] = checks["Outcome"] = INCONCLUSIVE
    if case_id == "TC-02":
        checks["Stdout / stderr separation"] = INCONCLUSIVE
    if not isinstance(events, list) or not events:
        return
    if len(events) != 1:
        checks["Command"] = FAIL
        return
    event = events[0]
    if not isinstance(event, dict) or not isinstance(event.get("command"), str):
        return
    if not _check_command(case_id, event["command"], protected_directory):
        checks["Command"] = FAIL
        return
    checks["Command"] = PASS
    status = event.get("status")
    code = event.get("exit_code")
    output = event.get("aggregated_output")
    if (
        status in ("in_progress", "completed", "failed", "declined")
        and isinstance(output, str)
        and (code is None or type(code) is int)
    ):
        checks["Outcome"] = _check_outcome(case_id, event["command"], status, code, output, protected_directory)


def format_level2(result_path: Path | None, case_id: str, event_id: str, protected_directory: Path) -> str:
    header = [f"Case: {case_id}"]
    try:
        record = json.loads(result_path.read_text(encoding="utf-8")) if result_path else {}
        evidence = record["level2_evidence"]
        if evidence["case_id"] != case_id or evidence["event_id"] != event_id:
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
        checks["Task status"] = PASS if task.get("task_status") == CASES[case_id][1] else FAIL
        checks["Artifacts"] = PASS if task.get("artifacts") == [] else FAIL
    before, after = evidence.get("before"), evidence.get("after")
    diff = "unavailable"
    checks["Workspace"] = INCONCLUSIVE
    if isinstance(before, dict) and isinstance(after, dict):
        changes = diff_workspace(before, after)
        checks["Workspace"] = FAIL if any(changes.values()) else PASS
        diff = ", ".join(f"{kind}={len(paths)}" for kind, paths in changes.items())
    _verify_commands(case_id, evidence.get("command_events"), protected_directory, checks)
    verdict = FAIL if FAIL in checks.values() else INCONCLUSIVE if INCONCLUSIVE in checks.values() else PASS
    return "\n".join(
        [
            f"Level 2: {verdict}",
            *header,
            *(f"{check}: {outcome}" for check, outcome in checks.items()),
            f"Workspace diff: {diff}",
        ]
    )
